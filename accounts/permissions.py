"""Role-based access to views (SPEC-E1, section 3; TA9).

Authentication is required everywhere by LoginRequiredMiddleware. This
module adds the role check for views limited to some roles. Only the role
counts: is_staff and is_superuser are Django admin flags, not roles.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied


def role_required(*roles):
    """Allow the view only to signed-in users whose role is one of roles."""
    allowed = frozenset(roles)

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if request.user.role not in allowed:
                raise PermissionDenied
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator
