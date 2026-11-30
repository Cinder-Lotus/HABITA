"""Audit events for authentication (SPEC-E1, section 7; TA6).

Django's auth signals cover every login path, including the admin login
added later. A successful login fails closed: errors from record_event
propagate and the login view runs inside transaction.atomic.

Failed logins, lockouts and logouts are audited best effort (see
_record_best_effort): a database error while auditing them must neither
keep a session alive nor roll back the failure counter of TA8.
"""

import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db import DatabaseError, transaction
from django.dispatch import receiver

from audit.models import AuditAction
from audit.services import record_event

from . import login_throttling
from .session_policy import start_session_clock

logger = logging.getLogger(__name__)


@receiver(user_logged_in, dispatch_uid="accounts_start_session_clock")
def start_clock(sender, request, user, **kwargs) -> None:
    start_session_clock(request.session)


@receiver(user_logged_in, dispatch_uid="accounts_audit_login")
def record_login(sender, request, user, **kwargs) -> None:
    record_event(AuditAction.LOGIN_SUCCEEDED, actor=user, request=request)


@receiver(user_logged_in, dispatch_uid="accounts_reset_login_throttle")
def reset_login_throttle(sender, request, user, **kwargs) -> None:
    login_throttling.reset(request, user.get_username())


@receiver(user_login_failed, dispatch_uid="accounts_audit_login_failed")
def record_failed_login(sender, credentials, request=None, **kwargs) -> None:
    # Nobody is authenticated, so there is no actor. An existing account is
    # referenced as the target; a username that matches no account is never
    # stored, because users sometimes type their password in that field.
    _record_best_effort(
        AuditAction.LOGIN_FAILED,
        target=_existing_account(_typed_username(credentials)),
        request=request,
    )


@receiver(user_login_failed, dispatch_uid="accounts_count_login_failure")
def count_login_failure(sender, credentials, request=None, **kwargs) -> None:
    username = _typed_username(credentials)
    if not username:
        return
    if login_throttling.register_failure(request, username):
        _record_best_effort(
            AuditAction.LOGIN_LOCKED_OUT, target=_existing_account(username), request=request
        )


@receiver(user_logged_out, dispatch_uid="accounts_audit_logout")
def record_logout(sender, request, user, **kwargs) -> None:
    """Audit a logout without ever blocking it.

    Django sends this signal before flushing the session. Ending a session
    is the safe outcome, so a database failure while auditing must not keep
    the user signed in. Only DatabaseError is tolerated, inside a savepoint
    so the surrounding transaction stays usable for the session flush; any
    other error is a bug and propagates. If the whole database is down the
    flush fails as well, so invalidation is not guaranteed in that case.
    """
    if user is None:  # logout without a session: nothing happened
        return
    _record_best_effort(AuditAction.LOGOUT, actor=user, request=request)


def _record_best_effort(action: str, **event) -> None:
    """Record an audit event, tolerating only database errors.

    The savepoint keeps the surrounding transaction usable, so the session
    flush (logout) or the failure counter (failed login) still commits. Any
    other error is a bug and propagates.
    """
    try:
        with transaction.atomic():
            record_event(action, **event)
    except DatabaseError as error:
        # Action and class name only: database messages can echo row values.
        logger.error("%s audit event could not be recorded (%s).", action, type(error).__name__)


def _typed_username(credentials) -> str | None:
    return credentials.get(get_user_model().USERNAME_FIELD)


def _existing_account(username):
    if not username:
        return None
    model = get_user_model()
    try:
        return model.objects.get_by_natural_key(username)
    except model.DoesNotExist:
        return None
