"""Evidence domain services (SPEC-E3, sections 9 and 10; ADR-0003, decision 6; E3-TA7).

Every write to evidence goes through these functions, with the lock order of
``inspections.locking`` (account, then the actor's own inspection; elements
and evidence are serialized by the inspection lock). Ownership comes from the
stored relations evidence → element → inspection → author, never from the
caller; authorization is re-read from the database under the account lock.

PostgreSQL and the filesystem share no transaction. The contract (section 10):

- **Adding** (``add_evidence``): it owns a durable transaction, checked before
  any file is written, so no caller can roll back a success already reported.
  Outside the transaction: preliminary checks, validation of the
  application's temporary file, and the write of the original bytes under a
  new server key, read back and compared with the received SHA-256 and size.
  Inside: the locks, the authoritative re-checks, the quotas, the row and its
  evidence_added event. A failure inside the block is a known rollback: the
  file this call wrote is deleted (compensation). A failure of the COMMIT
  itself is uncertain unless PostgreSQL rejected it (an integrity error):
  the file is kept and the uncertainty reported, never retried.
- **Removing** (``remove_evidence``, element removal): the row and its
  evidence_removed event go in the transaction; the file is deleted only
  after the commit (``on_commit``). evidence_removed means a confirmed
  logical removal, not a physical deletion.
- **Describing** (``update_evidence_description``): the row only; no event.

Residual windows, found by ``manage.py reconcile_evidence``: a crash between
the file write and the commit, an uncertain commit, a failed compensation or
a failed deletion after the commit leave an orphan file; an external deletion
leaves a row without its file.
"""

import hashlib
import logging
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files import File
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Sum
from django.http import HttpRequest

from accounts.authorization import can_issue_verdicts
from audit.models import AuditAction
from audit.services import record_event
from inspections import evidence_storage
from inspections.audit_metadata import evidence_metadata
from inspections.evidence_upload import ReceivedFile
from inspections.evidence_validation import EvidenceValidationError, validate_evidence
from inspections.locking import NOT_AUTHORIZED_MESSAGE, evidence_writer, join_evidence_writers, lock_draft
from inspections.models import (
    EVIDENCE_DESCRIPTION_MAX_LENGTH,
    IMMUTABLE_MESSAGE,
    ORIGINAL_NAME_MAX_LENGTH,
    EvidenceKind,
    Inspection,
    InspectionElement,
    InspectionEvidence,
    InspectionImmutableError,
    InspectionStatus,
)

logger = logging.getLogger(__name__)

# Persistent quotas (SPEC-E3, section 7.3), checked under the inspection lock.
EVIDENCE_PER_ELEMENT_MAX = 10
INSPECTION_EVIDENCE_MAX_BYTES = 200 * 1024 * 1024  # 209,715,200 bytes
READ_BACK_CHUNK_BYTES = 1024 * 1024
DEFAULT_DISPLAY_NAME = "evidencia"
DUPLICATE_CONSTRAINT = "inspections_evidence_unique_content_per_element"

REJECTION_MESSAGES = {
    "duplicate": "Este archivo ya está adjunto a este elemento.",
    "element_full": f"Este elemento ya tiene el máximo de {EVIDENCE_PER_ELEMENT_MAX} evidencias.",
    "inspection_full": "La inspección superaría el máximo de 200 MiB de evidencias.",
    "storage_unavailable": "No se pudo guardar el archivo; inténtalo más tarde.",
    "save_failed": "No se pudo guardar la evidencia; inténtalo de nuevo.",
}
UNCERTAIN_MESSAGE = "No se pudo confirmar si la evidencia se guardó; revisa la lista antes de reintentar."


class EvidenceRejected(Exception):
    """This file was not stored; ``message`` is a fixed Spanish text for the user."""

    def __init__(self, code: str, message: str | None = None):
        self.code = code
        self.message = message or REJECTION_MESSAGES[code]
        super().__init__(self.message)


class EvidenceOutcomeUncertain(Exception):
    """The commit failed in a way that does not prove a rollback; the file is kept for the diagnosis."""

    def __init__(self):
        self.message = UNCERTAIN_MESSAGE
        super().__init__(self.message)


@dataclass(frozen=True)
class EvidenceResult:
    """The outcome of one file of a request (SPEC-E3, section 9.1)."""

    original_name: str
    saved: bool
    code: str | None = None
    message: str = ""
    evidence: InspectionEvidence | None = None


# --- Adding (section 10.2) ------------------------------------------------------------------------


def add_evidence(
    actor,
    inspection_id: int,
    element_id: int,
    received: ReceivedFile,
    *,
    description: str = "",
    request: HttpRequest | None = None,
) -> InspectionEvidence:
    """Store one received file as evidence of an element of the actor's draft.

    Raises ``ValidationError`` (description), ``RuntimeError`` (called inside a
    transaction), ``PermissionDenied``, ``Inspection.DoesNotExist`` /
    ``InspectionElement.DoesNotExist``, ``InspectionImmutableError``,
    ``EvidenceRejected`` (this file only) or ``EvidenceOutcomeUncertain``.
    """
    description = _validated_description(description)
    _require_outermost_transaction()
    _preliminary_check(actor, inspection_id, element_id)
    try:
        validated = validate_evidence(received.temporary_path)
    except EvidenceValidationError as error:
        raise EvidenceRejected(error.code, error.message) from None
    with evidence_writer():  # a backup never sees this file half way (SPEC-E4, section 5)
        return _store_and_register(actor, inspection_id, element_id, received, validated, description, request)


def _store_and_register(actor, inspection_id, element_id, received, validated, description, request) -> InspectionEvidence:
    key = _store(received, validated.content_type)

    body_completed = False
    try:
        with transaction.atomic(durable=True):
            inspection = lock_draft(actor, inspection_id)
            element = inspection.elements.get(pk=element_id)
            _check_quotas_and_duplicates(inspection, element, received)
            evidence = InspectionEvidence(
                element=element,
                kind=EvidenceKind.PHOTO if validated.content_type.startswith("image/") else EvidenceKind.VIDEO,
                content_type=validated.content_type,
                storage_key=key,
                size_bytes=received.size,
                sha256=received.sha256,
                original_name=display_name(received.original_name),
                description=description,
            )
            evidence.full_clean(validate_constraints=False)  # the constraints are the database's
            evidence.save()
            record_event(
                AuditAction.EVIDENCE_ADDED,
                actor=actor,
                target=inspection,
                request=request,
                metadata=evidence_metadata(evidence),
            )
            body_completed = True
    except Exception as error:
        replacement = _after_failed_addition(error, key, committed_body=body_completed)
        if replacement is None:
            raise
        raise replacement from error
    return evidence


def add_evidence_files(
    actor,
    inspection_id: int,
    element_id: int,
    files: Sequence[ReceivedFile],
    *,
    request: HttpRequest | None = None,
) -> list[EvidenceResult]:
    """Add each file on its own; a rejected or uncertain file does not stop the others.

    Authorization, ownership and immutability errors stop the batch and reach
    the caller (403, 404 or read-only), as for any other write. Files already
    stored before such an error stay stored: RF-10 does not ask for an atomic batch.
    """
    results = []
    for received in files:
        name = display_name(received.original_name)
        try:
            evidence = add_evidence(actor, inspection_id, element_id, received, request=request)
        except EvidenceRejected as error:
            results.append(EvidenceResult(name, saved=False, code=error.code, message=error.message))
        except EvidenceOutcomeUncertain as error:
            results.append(EvidenceResult(name, saved=False, code="uncertain", message=error.message))
        else:
            results.append(EvidenceResult(name, saved=True, evidence=evidence))
    return results


def display_name(client_name: str) -> str:
    """The client's file name as display text: no control or format characters, at most 255 characters."""
    cleaned = "".join(char for char in client_name if not unicodedata.category(char).startswith("C")).strip()
    return cleaned[:ORIGINAL_NAME_MAX_LENGTH] or DEFAULT_DISPLAY_NAME


def _validated_description(description: str) -> str:
    description = (description or "").strip()
    if len(description) > EVIDENCE_DESCRIPTION_MAX_LENGTH:
        raise ValidationError(
            {"description": f"La descripción admite como máximo {EVIDENCE_DESCRIPTION_MAX_LENGTH} caracteres."}
        )
    return description


def _require_outermost_transaction() -> None:
    """Fail before any file is written if called inside a transaction.

    Django's durable rule covers atomic blocks. Manual transaction mode
    (autocommit off, no atomic block) is also a transaction the caller owns:
    Django would not commit the durable block on exit, so the addition could
    be reported as saved and rolled back afterwards.
    """
    connection = transaction.get_connection()
    if not connection.in_atomic_block and not connection.get_autocommit():
        raise RuntimeError("add_evidence needs autocommit mode: it owns its transaction.")
    with transaction.atomic(durable=True):
        pass


def _preliminary_check(actor, inspection_id: int, element_id: int) -> None:
    """Cheap, lock-free checks so a doomed request skips validation and the file write.

    Only an early answer: the authoritative checks run again under the locks.
    The order mirrors the locked one (ownership first, then authorization).
    """
    inspection = Inspection.objects.only("status").get(pk=inspection_id, author_id=actor.pk)
    if not can_issue_verdicts(actor):
        raise PermissionDenied(NOT_AUTHORIZED_MESSAGE)
    if inspection.status != InspectionStatus.DRAFT:
        raise InspectionImmutableError(IMMUTABLE_MESSAGE)
    if not InspectionElement.objects.filter(pk=element_id, inspection_id=inspection_id).exists():
        raise InspectionElement.DoesNotExist


def _store(received: ReceivedFile, content_type: str) -> str:
    """Write the original bytes under a new key and prove the stored copy is the received one."""
    try:
        with Path(received.temporary_path).open("rb") as handle:
            key = evidence_storage.save_new(File(handle), content_type)
    except evidence_storage.EvidenceStorageError as error:
        logger.warning("Evidence file could not be stored (%s).", type(error).__name__)
        raise EvidenceRejected("storage_unavailable") from error

    if _stored_digest(key) != (received.sha256, received.size):
        logger.error("Stored evidence differs from the received upload; key %s removed.", key)
        _compensate(key)
        raise EvidenceRejected("save_failed")
    return key


def _stored_digest(key: str) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with evidence_storage.open_for_reading(key) as handle:
        while chunk := handle.read(READ_BACK_CHUNK_BYTES):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _is_duplicate(element: InspectionElement, sha256: str) -> bool:
    return element.evidence.filter(sha256=sha256).exists()


def _check_quotas_and_duplicates(inspection: Inspection, element: InspectionElement, received: ReceivedFile) -> None:
    """Under the inspection lock, so concurrent additions see each other's committed rows."""
    if _is_duplicate(element, received.sha256):
        raise EvidenceRejected("duplicate")
    if element.evidence.count() >= EVIDENCE_PER_ELEMENT_MAX:
        raise EvidenceRejected("element_full")
    stored_bytes = InspectionEvidence.objects.filter(element__inspection=inspection).aggregate(
        total=Sum("size_bytes")
    )["total"] or 0
    if stored_bytes + received.size > INSPECTION_EVIDENCE_MAX_BYTES:
        raise EvidenceRejected("inspection_full")


def _after_failed_addition(error: Exception, key: str, *, committed_body: bool) -> Exception | None:
    """Compensate a known rollback or keep the file after an uncertain commit; return what to raise.

    None means re-raise ``error`` itself (domain errors: authorization, ownership, immutability, quotas).
    """
    if committed_body and not isinstance(error, IntegrityError):
        # The COMMIT itself failed without PostgreSQL rejecting it: the row may exist.
        logger.error("Evidence commit outcome is uncertain; file kept under key %s.", key)
        return EvidenceOutcomeUncertain()

    # A failure inside the block, or a commit PostgreSQL rejected: the transaction rolled back.
    _compensate(key)
    if isinstance(error, IntegrityError) and _violated_constraint(error) == DUPLICATE_CONSTRAINT:
        return EvidenceRejected("duplicate")
    if isinstance(error, DatabaseError | ValidationError):
        logger.error("Evidence could not be saved (%s); its file was compensated.", type(error).__name__)
        return EvidenceRejected("save_failed")
    return None


def _violated_constraint(error: IntegrityError) -> str | None:
    """The constraint PostgreSQL reported (psycopg's diagnostics), or None."""
    return getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)


def _compensate(key: str) -> None:
    """Delete the file this operation wrote; a failure leaves a logged, diagnosable orphan."""
    try:
        evidence_storage.delete_stored(key)
    except evidence_storage.EvidenceStorageError:
        logger.warning("Compensation failed; orphan evidence file left under key %s.", key)


# --- Describing (section 9.3) ------------------------------------------------------------------------


def update_evidence_description(actor, inspection_id: int, evidence_id: int, *, description: str) -> InspectionEvidence:
    """Replace the description of evidence in the actor's draft; the file and its metadata never change."""
    description = _validated_description(description)
    with transaction.atomic():
        inspection = lock_draft(actor, inspection_id)
        evidence = InspectionEvidence.objects.get(pk=evidence_id, element__inspection=inspection)
        evidence.description = description
        evidence.save(update_fields=["description"])
    return evidence


# --- Removing (sections 9.4 and 10.3) ----------------------------------------------------------------


def remove_evidence(actor, inspection_id: int, evidence_id: int, *, request: HttpRequest | None = None) -> None:
    """Logically remove evidence of the actor's draft; its file is deleted after the commit."""
    with transaction.atomic():
        join_evidence_writers()
        inspection = lock_draft(actor, inspection_id)
        evidence = InspectionEvidence.objects.get(pk=evidence_id, element__inspection=inspection)
        remove_locked_evidence(evidence, actor=actor, inspection=inspection, request=request)


def remove_locked_evidence(
    evidence: InspectionEvidence, *, actor, inspection: Inspection, request: HttpRequest | None = None
) -> None:
    """Remove one evidence row with its event; the caller holds the draft lock inside its transaction.

    Shared by ``remove_evidence`` and ``inspections.services.remove_element``.
    """
    metadata = evidence_metadata(evidence)  # needs the primary key, gone after the delete
    key = evidence.storage_key
    evidence.delete()
    record_event(AuditAction.EVIDENCE_REMOVED, actor=actor, target=inspection, request=request, metadata=metadata)
    transaction.on_commit(lambda: _delete_after_commit(key), robust=True)


def _delete_after_commit(key: str) -> None:
    try:
        evidence_storage.delete_stored(key)
    except evidence_storage.EvidenceStorageError:
        # The logical removal stays confirmed; the file is left as a diagnosable orphan.
        logger.warning("Removed evidence file could not be deleted; orphan key %s.", key)
