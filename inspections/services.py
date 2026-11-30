"""Inspection domain services (SPEC-E2, sections 6, 7, 10 and 11; E2-TA6).

Every write to an inspection goes through these functions; views and HTMX
fragments only call them. Authorship, state, code, versions, snapshot and
dates never come from the caller (section 10.1).

Each write runs in one transaction with the single lock order of section 11,
implemented once in ``inspections.locking`` (account, then the actor's own
inspection, then housing and parts). Ownership is decided before
authorization, so someone else's inspection is "not found" for every account
(404), and only one's own records answer "not authorized" (403), as the
matrix of section 10.1 requires.

Elements with evidence (SPEC-E3, section 9.5): their type cannot change, and
removing one requires confirming the number of evidence items it carries;
the evidence goes through ``inspections.evidence_services``.

Domain errors, translated to HTTP by the callers (E2-TA7):

- ``PermissionDenied``: the actor is not an active, technically authorized account.
- ``Inspection.DoesNotExist`` / ``InspectionElement.DoesNotExist``: missing or
  someone else's; both look the same, so existence is never revealed.
- ``InspectionImmutableError``: the inspection is already submitted.
- ``ValidationError``: invalid or incomplete data; nothing is written.

Elements, findings and insurance are read without their own row locks: the
inspection lock serializes every service that writes them. Writes that
bypass the services are still stopped by the model guards and the database
constraints, but are not serialized.
"""

import datetime
from collections.abc import Sequence
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.http import HttpRequest
from django.utils import timezone

from audit.models import AuditAction
from audit.services import record_event
from inspections import catalog, evidence_services, evidence_storage
from inspections.audit_metadata import inspection_created_metadata, inspection_submitted_metadata
from inspections.catalog import Severity
from inspections.locking import join_evidence_writers
from inspections.locking import lock_draft as _lock_draft
from inspections.locking import lock_own_inspection_for_writing as _lock_own_inspection_for_writing
from inspections.locking import require_authorized as _require_authorized
from inspections.models import (
    FORM_VERSIONS,
    LAST_FORM_STEP,
    ElementCondition,
    Finding,
    Inspection,
    InspectionElement,
    InspectionEvidence,
    InspectionStatus,
    InsuranceInfo,
    InsuranceStatus,
    Verdict,
)
from properties.services import create_housing, housing_snapshot, lock_housing, update_housing, validate_housing

# The six-step form of SPEC-E3, section 8, recorded at submission (RN-09); see FORM_VERSIONS.
CURRENT_FORM_VERSION = "2026.2"

HOUSING_STEP, ELEMENTS_STEP, EVIDENCE_STEP, INSURANCE_STEP, VERDICT_STEP = 1, 2, 3, 4, 5

EVIDENCE_STEP_NEEDS_ELEMENTS = "Completa antes el paso de elementos."
EVIDENCE_STEP_PENDING = "Revisa y confirma el paso de evidencias, aunque no adjuntes ninguna."
EVIDENCE_UNAVAILABLE = "La evidencia «{name}» no está disponible; quítala y vuelve a subirla."
EVIDENCE_NOT_IN_FORM_VERSION = "La versión vigente del formulario no admite evidencias."

TYPE_LOCKED_MESSAGE = "No puedes cambiar el tipo de un elemento con evidencias: quítalas o registra otro elemento."



@dataclass(frozen=True)
class FindingData:
    """A damage or crack chosen for an element; its category always comes from the catalog."""

    code: str
    detail: str = ""


# --- Creation and draft steps ----------------------------------------------------


def create_inspection(
    actor,
    *,
    address: str,
    neighborhood: str,
    commune: int,
    housing_type: str,
    floors: int,
    inspection_date: datetime.date,
    request: HttpRequest | None = None,
) -> Inspection:
    """Step 1: create the housing and the draft with its code, and record inspection_created."""
    with transaction.atomic():
        _require_authorized(actor)
        housing = _validated_step_one(
            inspection_date,
            lambda: create_housing(
                created_by=actor,
                address=address,
                neighborhood=neighborhood,
                commune=commune,
                housing_type=housing_type,
                floors=floors,
            ),
        )
        inspection = Inspection(
            housing=housing,
            author_id=actor.pk,
            inspection_date=inspection_date,
            catalog_version=catalog.CURRENT_CATALOG_VERSION,
            last_completed_step=HOUSING_STEP,
            created_at=timezone.now(),
        )
        inspection.full_clean(exclude=["code"])  # the code is assigned when saving
        inspection.save()
        record_event(
            AuditAction.INSPECTION_CREATED,
            actor=actor,
            target=inspection,
            request=request,
            metadata=inspection_created_metadata(inspection),
        )
    return inspection


def save_housing_step(
    actor,
    inspection_id: int,
    *,
    address: str,
    neighborhood: str,
    commune: int,
    housing_type: str,
    floors: int,
    inspection_date: datetime.date,
) -> Inspection:
    """Step 1 of an existing draft. In E2 each draft owns its housing, so editing it here is safe."""
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        _validated_step_one(
            inspection_date,
            lambda: update_housing(
                lock_housing(inspection.housing_id),
                address=address,
                neighborhood=neighborhood,
                commune=commune,
                housing_type=housing_type,
                floors=floors,
            ),
        )
        inspection.inspection_date = inspection_date
        _save_step(inspection, HOUSING_STEP, ["inspection_date"])
    return inspection


def complete_elements_step(actor, inspection_id: int) -> Inspection:
    """Step 2 finished: elements are saved one operation at a time, and none is required."""
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        _save_step(inspection, ELEMENTS_STEP, [])
    return inspection


def complete_evidence_step(actor, inspection_id: int) -> Inspection:
    """Step 3 confirmed, with or without evidence: the only way to complete it (SPEC-E3, section 8.3).

    Needs the elements step; confirming again changes nothing.
    """
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        if inspection.last_completed_step < ELEMENTS_STEP:
            raise ValidationError(EVIDENCE_STEP_NEEDS_ELEMENTS)
        _save_step(inspection, EVIDENCE_STEP, [])
    return inspection


def save_insurance_step(actor, inspection_id: int, *, status: str, insurer: str = "", notes: str = "") -> InsuranceInfo:
    """Step 3: create or replace the insurance record (RN-07)."""
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        insurance = InsuranceInfo.objects.filter(inspection=inspection).first() or InsuranceInfo(inspection=inspection)
        insurance.status = status
        insurance.insurer = insurer.strip()
        insurance.notes = notes.strip()
        _validate_insurer(insurance)
        insurance.full_clean()
        insurance.save()
        _save_step(inspection, INSURANCE_STEP, [])
    return insurance


def _validate_insurer(insurance: InsuranceInfo) -> None:
    """RN-07 with a message on the field; the database CHECK stays as a backstop."""
    if insurance.status == InsuranceStatus.YES and not insurance.insurer:
        raise ValidationError({"insurer": "Indica la aseguradora."})
    if insurance.status != InsuranceStatus.YES and insurance.insurer:
        raise ValidationError({"insurer": "La aseguradora solo se indica si la vivienda tiene seguro."})


def save_verdict_step(
    actor,
    inspection_id: int,
    *,
    verdict: str | None,
    observations: str,
    recommendations: str,
    no_damage_justification: str | None = None,
) -> Inspection:
    """Step 4. A draft may keep an empty verdict and texts; submission requires them (section 6.4).

    verdict, observations and recommendations are always replaced (an empty
    value clears them). no_damage_justification is only required when no
    element is damaged, so the step form may not show it: None (omitted)
    keeps the saved value, a string replaces it, and "" clears it.
    """
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        inspection.verdict = verdict or None
        inspection.observations = observations.strip()
        inspection.recommendations = recommendations.strip()
        if no_damage_justification is not None:
            inspection.no_damage_justification = no_damage_justification.strip()
        _save_step(
            inspection, VERDICT_STEP, ["verdict", "observations", "recommendations", "no_damage_justification"]
        )
    return inspection


# --- Elements and findings (section 6.3) -----------------------------------------------


def add_element(
    actor,
    inspection_id: int,
    *,
    element_type: str,
    condition: str,
    location: str,
    description: str,
    severity: str | None = None,
    findings: Sequence[FindingData] = (),
) -> InspectionElement:
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        last_position = inspection.elements.aggregate(last=Max("position"))["last"] or 0
        element = InspectionElement(inspection=inspection, position=last_position + 1)
        _write_element(
            element,
            element_type=element_type,
            condition=condition,
            location=location,
            description=description,
            severity=severity,
            findings=findings,
        )
    return element


def update_element(
    actor,
    inspection_id: int,
    element_id: int,
    *,
    element_type: str,
    condition: str,
    location: str,
    description: str,
    severity: str | None = None,
    findings: Sequence[FindingData] = (),
) -> InspectionElement:
    """Replace an element and its findings; on any error the stored ones stay as they were.

    Its evidence is kept; its type cannot change while it has evidence (SPEC-E3, section 9.5).
    """
    with transaction.atomic():
        inspection = _lock_draft(actor, inspection_id)
        element = inspection.elements.get(pk=element_id)
        if element_type != element.element_type and element.evidence.exists():
            raise ValidationError({"element_type": TYPE_LOCKED_MESSAGE})
        _write_element(
            element,
            element_type=element_type,
            condition=condition,
            location=location,
            description=description,
            severity=severity,
            findings=findings,
        )
    return element


def remove_element(
    actor,
    inspection_id: int,
    element_id: int,
    *,
    confirm_evidence_removal: int | None = None,
    request: HttpRequest | None = None,
) -> None:
    """Remove an element of a draft; its findings go with it.

    An element with evidence is removed only when ``confirm_evidence_removal``
    equals its current number of evidence items (SPEC-E3, section 9.5): a
    missing or stale confirmation, for example from a page opened before
    another tab added evidence, removes nothing. Each evidence item is removed
    with its evidence_removed event in this transaction; its file is deleted
    after the commit.
    """
    with transaction.atomic():
        join_evidence_writers()  # before any row lock (inspections.locking)
        inspection = _lock_draft(actor, inspection_id)
        element = inspection.elements.get(pk=element_id)
        evidence = list(element.evidence.all())
        if evidence and confirm_evidence_removal != len(evidence):
            raise ValidationError(
                {
                    "confirm_evidence_removal": (
                        f"Confirma que quieres quitar el elemento y sus {len(evidence)} evidencias."
                    )
                }
            )
        for item in evidence:
            evidence_services.remove_locked_evidence(item, actor=actor, inspection=inspection, request=request)
        element.delete()


def _write_element(element: InspectionElement, *, element_type, condition, location, description, severity, findings):
    element.element_type = element_type
    element.condition = condition
    element.location = location.strip()
    element.description = description.strip()
    element.severity = severity or None
    _validate_severity(element)
    element.full_clean()
    options = _validated_findings(element, findings)
    element.save()
    element.findings.all().delete()
    for finding, option in zip(findings, options, strict=True):
        stored = Finding(element=element, category=option.category, code=option.code, detail=finding.detail.strip())
        try:
            stored.full_clean()
        except ValidationError as error:
            raise ValidationError({"findings": error.messages}) from error
        stored.save()


def _validate_severity(element: InspectionElement) -> None:
    """RN-05 and section 6.3, with a message on the field.

    The database CHECK enforces the same rule as a backstop; its own error
    would reach the user as a generic constraint message.
    """
    damaged = element.condition == ElementCondition.DAMAGED
    if damaged and element.severity not in Severity.values:
        raise ValidationError({"severity": "Elige la severidad del daño."})
    if not damaged and element.severity is not None:
        raise ValidationError({"severity": "Un elemento sin daños observados no lleva severidad."})


def _validated_findings(element: InspectionElement, findings: Sequence[FindingData]) -> list[catalog.CatalogOption]:
    """Findings must match the condition and the element type in the inspection's catalog version."""
    damaged = element.condition == ElementCondition.DAMAGED
    if damaged and not findings:
        raise ValidationError({"findings": "Selecciona al menos un daño o grieta para el elemento con daños."})
    if not damaged and findings:
        raise ValidationError({"findings": "Un elemento sin daños observados no lleva daños ni grietas."})
    codes = [finding.code for finding in findings]
    if len(set(codes)) != len(codes):
        raise ValidationError({"findings": "Cada daño o grieta se selecciona una sola vez."})

    version = element.inspection.catalog_version
    try:
        return [_catalog_option(version, element.element_type, finding) for finding in findings]
    except ValidationError as error:
        raise ValidationError({"findings": error.messages}) from error


def _catalog_option(version: str, element_type: str, finding: FindingData) -> catalog.CatalogOption:
    option = catalog.validate_element_type(version, element_type).option(finding.code)
    category = option.category if option else ""
    return catalog.validate_finding(version, element_type, category, finding.code, finding.detail)


# --- Submission (sections 6, 7.1 and 11) ----------------------------------------------------


def validate_submission(inspection: Inspection) -> None:
    """Check that the inspection is complete, reporting every problem at once.

    Raises ValidationError keyed by part (inspection_date, housing, elements,
    no_damage_justification, evidence, evidence_files, insurance, verdict,
    observations, recommendations). Stored data is revalidated with the rules
    in force now.
    """
    errors: dict[str, list[str]] = {}

    def problem(key: str, message: str) -> None:
        errors.setdefault(key, []).append(message)

    date_problem = _inspection_date_problem(inspection.inspection_date)
    if date_problem:
        problem("inspection_date", date_problem)
    try:
        validate_housing(inspection.housing)
    except ValidationError as error:
        problem("housing", "Revisa los datos de la vivienda: " + " ".join(error.messages))

    elements = list(inspection.elements.prefetch_related("findings"))
    for element in elements:
        element_problem = _element_problem(element)
        if element_problem:
            problem("elements", element_problem)
    if not any(element.condition == ElementCondition.DAMAGED for element in elements):
        if not inspection.no_damage_justification.strip():
            problem("no_damage_justification", "Sin elementos con daños, justifica la ausencia de daños.")

    insurance = InsuranceInfo.objects.filter(inspection=inspection).first()
    if insurance is None:
        problem("insurance", "Indica si la vivienda tiene seguro.")
    else:
        try:
            insurance.full_clean()
        except ValidationError as error:
            problem("insurance", "Revisa el seguro: " + " ".join(error.messages))

    _evidence_problems(inspection, problem)

    if inspection.verdict not in Verdict.values:
        problem("verdict", "Elige el veredicto de habitabilidad.")
    if not inspection.observations.strip():
        problem("observations", "Escribe las observaciones.")
    if not inspection.recommendations.strip():
        problem("recommendations", "Escribe las recomendaciones.")

    if errors:
        raise ValidationError(errors)


def submit_inspection(actor, inspection_id: int, *, confirmed: bool, request: HttpRequest | None = None) -> bool:
    """Submit a complete draft: snapshot, versions, verdict, timestamp and event commit together.

    Returns True when submitted now. Returns False, changing nothing and
    recording nothing, if it was already submitted (double confirmation).
    The verdict is exactly the one the inspector chose; nothing infers it.
    """
    with transaction.atomic():
        inspection = _lock_own_inspection_for_writing(actor, inspection_id)
        if inspection.status == InspectionStatus.SUBMITTED:
            return False
        if not confirmed:
            raise ValidationError({"confirmed": "Marca la casilla de confirmación para presentar la inspección."})

        inspection.housing = lock_housing(inspection.housing_id)
        validate_submission(inspection)
        snapshot = housing_snapshot(inspection.housing)
        inspection.snapshot_address = snapshot.address
        inspection.snapshot_neighborhood = snapshot.neighborhood
        inspection.snapshot_commune = snapshot.commune
        inspection.snapshot_housing_type = snapshot.housing_type
        inspection.snapshot_floors = snapshot.floors
        inspection.status = InspectionStatus.SUBMITTED
        inspection.form_version = CURRENT_FORM_VERSION
        inspection.submitted_at = timezone.now()
        inspection.last_completed_step = LAST_FORM_STEP
        inspection.save()
        record_event(
            AuditAction.INSPECTION_SUBMITTED,
            actor=actor,
            target=inspection,
            request=request,
            metadata=inspection_submitted_metadata(inspection),
        )
    return True


def _evidence_problems(inspection: Inspection, problem) -> None:
    """SPEC-E3, section 9.7: step 3 confirmed and each recorded file present with its size.

    Presence and size only: the SHA-256 is not recomputed (R25). The version
    invariant of section 8.2 keeps evidence out of a form version without the step.
    """
    if inspection.last_completed_step < EVIDENCE_STEP:
        problem("evidence", EVIDENCE_STEP_PENDING)
    evidence = InspectionEvidence.objects.filter(element__inspection=inspection).order_by("element__position", "pk")
    rows = list(evidence.only("storage_key", "size_bytes", "original_name"))
    if rows and not FORM_VERSIONS[CURRENT_FORM_VERSION].has_evidence_step:
        problem("evidence_files", EVIDENCE_NOT_IN_FORM_VERSION)
        return
    for item in rows:
        if evidence_storage.stored_size(item.storage_key) != item.size_bytes:
            problem("evidence_files", EVIDENCE_UNAVAILABLE.format(name=evidence_services.display_name(item.original_name)))


def _element_problem(element: InspectionElement) -> str | None:
    label = f"Elemento «{element.location}»"
    try:
        element.full_clean()
        stored = list(element.findings.all())
        options = _validated_findings(element, [FindingData(finding.code, finding.detail) for finding in stored])
    except ValidationError as error:
        return f"{label}: " + " ".join(error.messages)
    if any(finding.category != option.category for finding, option in zip(stored, options, strict=True)):
        return f"{label}: la categoría de un hallazgo no corresponde al catálogo."
    return None


# --- Locking, authorization and shared checks ---------------------------------------------


def _save_step(inspection: Inspection, step: int, fields: list[str]) -> None:
    """Write only the step's fields; progress advances only from the step just before (SPEC-E3, section 8.3).

    It never goes backwards and never skips a step: saving a later step with
    an earlier one pending keeps the data and leaves progress where it was.
    """
    if inspection.last_completed_step == step - 1:
        inspection.last_completed_step = step
    inspection.full_clean()
    inspection.save(update_fields=[*fields, "last_completed_step", "updated_at"])


def _validated_step_one(inspection_date: datetime.date | None, write_housing):
    """Run the housing write and the date check, reporting both sets of errors together.

    A housing written before a date error is undone by the caller's
    transaction, which the raised ValidationError rolls back.
    """
    errors: dict = {}
    date_problem = _inspection_date_problem(inspection_date)
    if date_problem:
        errors["inspection_date"] = [date_problem]
    try:
        housing = write_housing()
    except ValidationError as error:
        errors = error.update_error_dict(errors)
    if errors:
        raise ValidationError(errors)
    return housing


def _inspection_date_problem(value: datetime.date | None) -> str | None:
    """RN-08: required and not after today's local date (America/Bogota)."""
    if value is None:
        return "Indica la fecha de la inspección."
    if value > timezone.localdate():
        return "La fecha de la inspección no puede ser posterior a hoy."
    return None
