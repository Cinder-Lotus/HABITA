"""Technical authorization to issue habitability verdicts (SPEC-E1, section 3).

Public interface of the accounts app for this rule. Other apps ask
can_issue_verdicts(); nothing reads the model field directly to decide.

The grant and revoke services are INTERNAL. The institutional policy on who
may grant or revoke the authorization is pending (SPEC-E1, open question 7).
They must not be exposed through views, URLs, forms, management commands or
admin actions, nor wired into any user-facing workflow, until that policy is
approved, implemented and tested. Being active, an administrator, staff or a
superuser is NOT institutional authority to call them.

The only approved exception is the local demonstration command
``verdict_authorization`` (SPEC-E2, section 9): disabled unless explicitly
enabled in development, always disabled in production, and recorded with
``channel=management_command``. Its actor is declared by a trusted local
operator, not authenticated through the web application.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest

from accounts.admin_site import has_admin_access
from audit.models import AuditAction
from audit.services import record_event

# Audit metadata values approved for the "channel" field (SPEC-E2, section 9).
MANAGEMENT_COMMAND_CHANNEL = "management_command"
APPROVED_CHANNELS = frozenset({MANAGEMENT_COMMAND_CHANNEL})

class AuthorizationTargetError(ValueError):
    """The account cannot receive the requested authorization change."""


def can_issue_verdicts(user, *, lock: bool = False) -> bool:
    """Whether a stored, active account holds the technical authorization.

    Reads the database rather than the instance, so stale or unsaved
    in-memory values never grant the authorization. Role, is_staff and
    is_superuser play no part.

    lock=True also locks the account row (SELECT ... FOR UPDATE) until the
    caller's transaction ends, so a concurrent grant or revocation, which
    locks the same row, waits for it (SPEC-E2, section 11). It must run
    inside transaction.atomic().
    """
    if user is None or not user.is_authenticated or user.pk is None:
        return False
    accounts = get_user_model().objects.filter(pk=user.pk)
    if lock:
        stored = accounts.select_for_update().values_list("is_active", "can_issue_verdicts").first()
        return stored == (True, True)
    return accounts.filter(is_active=True, can_issue_verdicts=True).exists()


def grant_verdict_authorization(
    user, *, granted_by, request: HttpRequest | None = None, channel: str | None = None
) -> bool:
    """Grant the authorization. Internal only: see the module docstring.

    Returns True if the stored value changed, False if it was already granted.
    channel, when given, must be an approved value and is recorded in the event.
    """
    return _set_verdict_authorization(user, True, actor=granted_by, request=request, channel=channel)


def revoke_verdict_authorization(
    user, *, revoked_by, request: HttpRequest | None = None, channel: str | None = None
) -> bool:
    """Revoke the authorization. Internal only: see the module docstring.

    Returns True if the stored value changed, False if it was not granted.
    Revoking from an inactive account is allowed.
    """
    return _set_verdict_authorization(user, False, actor=revoked_by, request=request, channel=channel)


def _set_verdict_authorization(user, value: bool, *, actor, request, channel) -> bool:
    if channel is not None and channel not in APPROVED_CHANNELS:
        raise ValueError("The audit channel is not an approved value.")
    if not _is_stored_account(actor):
        raise PermissionDenied("Se requiere una cuenta registrada para cambiar la habilitación.")
    if not _is_stored_account(user):
        raise AuthorizationTargetError("La cuenta afectada no está registrada.")
    if actor.pk == user.pk:
        raise PermissionDenied("Nadie puede cambiar su propia habilitación.")

    with transaction.atomic():
        locked_actor, target = _lock_accounts(actor.pk, user.pk)

        if not locked_actor.is_active:
            raise PermissionDenied("La cuenta que realiza el cambio está inactiva.")
        if channel == MANAGEMENT_COMMAND_CHANNEL and not has_admin_access(locked_actor):
            # Read from the locked row, so a concurrent loss of admin access is honored.
            raise PermissionDenied("La cuenta que realiza el cambio debe tener acceso a la administración.")
        if value and not target.is_active:
            raise AuthorizationTargetError("No se puede habilitar una cuenta inactiva.")
        if target.can_issue_verdicts == value:
            return False

        target.can_issue_verdicts = value
        target.save(update_fields=["can_issue_verdicts"])
        # Same transaction: if auditing fails, the change is rolled back.
        record_event(
            AuditAction.VERDICT_AUTHORIZATION_GRANTED
            if value
            else AuditAction.VERDICT_AUTHORIZATION_REVOKED,
            actor=locked_actor,
            target=target,
            request=request,
            metadata=None if channel is None else {"channel": channel},
        )
    return True


def _is_stored_account(user) -> bool:
    return user is not None and user.is_authenticated and user.pk is not None


def _lock_accounts(actor_pk, target_pk):
    """Lock both rows, in primary-key order to avoid deadlocks, and reload them."""
    accounts = {
        account.pk: account
        for account in get_user_model()
        .objects.select_for_update()
        .filter(pk__in=[actor_pk, target_pk])
        .order_by("pk")
    }
    if actor_pk not in accounts:
        raise PermissionDenied("La cuenta que realiza el cambio no existe.")
    if target_pk not in accounts:
        raise AuthorizationTargetError("La cuenta afectada no existe.")
    return accounts[actor_pk], accounts[target_pk]
