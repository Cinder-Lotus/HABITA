"""Login throttling (SPEC-E1, section 5.3; TA8).

Rule: a (username, IP address) pair with FAILURE_LIMIT failed logins inside
the last FAILURE_WINDOW is locked out; even the correct password is refused.
Each failure expires on its own once it is FAILURE_WINDOW old, so the lockout
ends when fewer than FAILURE_LIMIT failures remain in the window. Attempts
made while locked out are not recorded and never extend the lockout. A
successful login clears the pair's failures. There is no account-only or
IP-only lockout.

Storage keeps a keyed HMAC of the case-folded username, never the username,
plus the client IP from REMOTE_ADDR and the failure times taken from the
server clock.

Concurrency: the pair's row is locked with SELECT ... FOR UPDATE when the
backend checks it and stays locked until the login request's transaction
ends, so simultaneous attempts for one pair are checked and counted one at a
time. This requires the login view to run inside transaction.atomic; outside
one, select_for_update raises and the login fails closed. Any future login
entry point (the Django admin in TA12) must run inside transaction.atomic.
"""

from datetime import datetime, timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import LoginThrottle

FAILURE_LIMIT = 5
FAILURE_WINDOW = timedelta(minutes=15)

_HMAC_SALT = "habita.accounts.login_throttling"
_LOCKED_OUT_ATTRIBUTE = "habita_login_locked_out"


def current_time() -> datetime:
    """Server time. Replaced in tests to simulate the passage of time."""
    return timezone.now()


def username_digest(username: str) -> str:
    """Keyed HMAC-SHA256 (Django's salted_hmac with SECRET_KEY) of the case-folded username."""
    return salted_hmac(_HMAC_SALT, username.casefold(), algorithm="sha256").hexdigest()


def is_locked_out(request: HttpRequest | None, username: str) -> bool:
    record = _locked_record(request, username)
    return len(_active_failures(record, current_time())) >= FAILURE_LIMIT


def was_locked_out(request: HttpRequest | None) -> bool:
    """Whether the backend refused this request because the pair is locked out."""
    return getattr(request, _LOCKED_OUT_ATTRIBUTE, False)


def register_failure(request: HttpRequest | None, username: str) -> bool:
    """Record a failed login. Returns True when this failure starts a lockout."""
    if was_locked_out(request):
        return False  # attempts during a lockout never extend it

    now = current_time()
    record = _locked_record(request, username)
    record.failures = [*_active_failures(record, now), now]
    record.updated_at = now
    record.save(update_fields=["failures", "updated_at"])
    # Housekeeping only: robust=True logs a cleanup error instead of failing
    # a response whose failure has already been committed.
    transaction.on_commit(purge_expired, robust=True)
    return len(record.failures) == FAILURE_LIMIT


def reset(request: HttpRequest | None, username: str) -> None:
    """Clear the pair's failures after a successful login."""
    LoginThrottle.objects.filter(
        username_digest=username_digest(username), ip_address=_client_ip(request)
    ).delete()


def purge_expired() -> int:
    """Delete records whose failures have all expired. Returns how many were deleted.

    Rows locked by an in-flight login are skipped, so purging never waits
    for or deadlocks with a login request.
    """
    cutoff = current_time() - FAILURE_WINDOW
    with transaction.atomic():
        stale = list(
            LoginThrottle.objects.select_for_update(skip_locked=True)
            .filter(updated_at__lte=cutoff)
            .values_list("pk", flat=True)
        )
        deleted, _ = LoginThrottle.objects.filter(pk__in=stale).delete()
    return deleted


class LoginThrottlingBackend:
    """Refuses authentication for locked-out pairs. Must come first in AUTHENTICATION_BACKENDS.

    It never authenticates anyone and has no get_user, so Django never uses
    it to load users. Raising PermissionDenied stops Django's authenticate()
    before any password is checked and still sends user_login_failed.
    """

    def authenticate(self, request, username=None, **credentials):
        if username is None:
            return None
        if is_locked_out(request, username):
            if request is not None:
                setattr(request, _LOCKED_OUT_ATTRIBUTE, True)
            raise PermissionDenied
        return None


def _locked_record(request: HttpRequest | None, username: str) -> LoginThrottle:
    # get_or_create relies on the unique constraint: when two requests create
    # the same pair at once, the loser re-reads the winner's row, locking it.
    record, _ = LoginThrottle.objects.select_for_update().get_or_create(
        username_digest=username_digest(username),
        ip_address=_client_ip(request),
        defaults={"updated_at": current_time()},
    )
    return record


def _active_failures(record: LoginThrottle, now: datetime) -> list[datetime]:
    return [failed_at for failed_at in record.failures if failed_at > now - FAILURE_WINDOW]


def _client_ip(request: HttpRequest | None) -> str | None:
    # REMOTE_ADDR only, as in the audit trail: X-Forwarded-For is client-controlled.
    if request is None:
        return None
    return request.META.get("REMOTE_ADDR") or None
