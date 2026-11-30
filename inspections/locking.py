"""The single lock order of the inspection services (SPEC-E2, section 11; SPEC-E3, section 10).

Shared by ``inspections.services`` and ``inspections.evidence_services`` so the
authorization policy and the lock order exist once:

1. the acting account row, re-reading activity and technical authorization
   with ``can_issue_verdicts(lock=True)``, which also serializes with a
   concurrent grant or revocation;
2. the inspection row, found only among the actor's own inspections;
3. then housing and the inspection's parts (elements, findings, insurance,
   evidence), which have no row locks of their own: the inspection lock
   serializes every service that writes them.

Ownership is decided before authorization, so someone else's inspection is
"not found" for every account (404) and only one's own answers "not
authorized" (403). The row-locking functions must run inside ``transaction.atomic()``.

Evidence maintenance lock (SPEC-E4, section 5), taken **before** step 1:
every write of evidence files (an addition, from its file write to its
commit or compensation; a removal transaction) holds a PostgreSQL advisory
lock in shared mode, and a backup or a quarantine holds it in exclusive
mode. No evidence write can start or commit while a backup runs, and since
writers take it before any row lock, there is a single order and no cycle.
"""

import logging
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection

from accounts.authorization import can_issue_verdicts
from inspections.models import IMMUTABLE_MESSAGE, Inspection, InspectionImmutableError, InspectionStatus

NOT_AUTHORIZED_MESSAGE = (
    "Necesitas una cuenta activa con habilitación técnica para crear, editar o presentar inspecciones."
)


EVIDENCE_MAINTENANCE_LOCK = 0x48414249_45564944  # "HABIEVID": the advisory lock key of evidence writes

logger = logging.getLogger(__name__)


def _execute(statement: str):
    with connection.cursor() as cursor:
        cursor.execute(statement, [EVIDENCE_MAINTENANCE_LOCK])
        return cursor.fetchone()[0]


def _release(statement: str) -> None:
    """Release a session-level lock without ever replacing the outcome of the operation.

    If the release cannot run (for example the database connection was lost
    with an uncertain commit), the connection is closed: PostgreSQL releases
    every session-level lock of a session when it ends, so no lock is left
    behind on a reused connection. Both cases are logged.
    """
    try:
        released = _execute(statement)
    except DatabaseError:
        logger.error("The evidence maintenance lock could not be released; closing the connection to release it.")
        try:
            connection.close()
        except DatabaseError:
            logger.error("Closing the connection failed too; the server releases the lock when the session ends.")
        return
    if not released:
        logger.warning("The evidence maintenance lock was not held by this session when released.")


@contextmanager
def evidence_writer():
    """Hold the maintenance lock in shared mode on this session (an addition, outside any transaction)."""
    _execute("SELECT pg_advisory_lock_shared(%s)")
    try:
        yield
    finally:
        _release("SELECT pg_advisory_unlock_shared(%s)")


def join_evidence_writers() -> None:
    """Hold the maintenance lock in shared mode until the current transaction ends (a removal)."""
    _execute("SELECT pg_advisory_xact_lock_shared(%s)")


@contextmanager
def excluding_evidence_writers():
    """Hold the maintenance lock in exclusive mode on this session: waits for writers in flight, blocks new ones."""
    _execute("SELECT pg_advisory_lock(%s)")
    try:
        yield
    finally:
        _release("SELECT pg_advisory_unlock(%s)")


def require_authorized(actor) -> None:
    """Lock order step 1: the account row, with activity and authorization read under the lock."""
    if not can_issue_verdicts(actor, lock=True):
        raise PermissionDenied(NOT_AUTHORIZED_MESSAGE)


def lock_own_inspection_for_writing(actor, inspection_id: int) -> Inspection:
    """Lock the account, then the actor's own inspection; only then decide on the authorization.

    Someone else's inspection is indistinguishable from a missing one.
    """
    authorized = can_issue_verdicts(actor, lock=True)
    inspection = Inspection.objects.select_for_update().get(pk=inspection_id, author_id=actor.pk)
    if not authorized:
        raise PermissionDenied(NOT_AUTHORIZED_MESSAGE)
    return inspection


def lock_draft(actor, inspection_id: int) -> Inspection:
    inspection = lock_own_inspection_for_writing(actor, inspection_id)
    if inspection.status != InspectionStatus.DRAFT:
        raise InspectionImmutableError(IMMUTABLE_MESSAGE)
    return inspection
