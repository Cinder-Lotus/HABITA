"""Session duration (SPEC-E1, section 5.2; TA7).

A session ends after HABITA_SESSION_IDLE_TIMEOUT seconds without user
activity, or HABITA_SESSION_ABSOLUTE_TIMEOUT seconds after login, whichever
comes first. Both timestamps live in the server-side session.

Only requests the server considers user actions refresh the activity time.
Views that answer automatic requests (for example periodic HTMX polling)
must be decorated with no_session_activity; the browser never decides what
counts as activity.
"""

import time
from functools import wraps

from django.conf import settings
from django.contrib.auth.models import AnonymousUser

STARTED_AT_KEY = "habita_session_started_at"
LAST_ACTIVITY_KEY = "habita_session_last_activity_at"
_COUNTS_AS_ACTIVITY_ATTRIBUTE = "counts_as_session_activity"


def current_timestamp() -> int:
    """Seconds since the epoch. Replaced in tests to simulate time."""
    return int(time.time())


def start_session_clock(session) -> None:
    """Record the login time as both the start and the last activity."""
    now = current_timestamp()
    session[STARTED_AT_KEY] = now
    session[LAST_ACTIVITY_KEY] = now


def no_session_activity(view_func):
    """Mark a view whose requests must not extend the session."""

    @wraps(view_func)
    def wrapper(*args, **kwargs):
        return view_func(*args, **kwargs)

    setattr(wrapper, _COUNTS_AS_ACTIVITY_ATTRIBUTE, False)
    return wrapper


def is_expired(session, now: int) -> bool:
    started_at = session.get(STARTED_AT_KEY)
    last_activity_at = session.get(LAST_ACTIVITY_KEY)
    if started_at is None or last_activity_at is None:
        return True  # fail closed: a signed-in session must carry both
    return (
        now - last_activity_at > settings.HABITA_SESSION_IDLE_TIMEOUT
        or now - started_at > settings.HABITA_SESSION_ABSOLUTE_TIMEOUT
    )


class SessionTimeoutMiddleware:
    """Ends expired sessions and records user activity. Place after AuthenticationMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and is_expired(request.session, current_timestamp()):
            # Not django.contrib.auth.logout: an expiry is not a user logout
            # and must not be audited as one.
            request.session.flush()
            request.user = AnonymousUser()
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.user.is_authenticated and getattr(
            view_func, _COUNTS_AS_ACTIVITY_ATTRIBUTE, True
        ):
            request.session[LAST_ACTIVITY_KEY] = current_timestamp()
        return None
