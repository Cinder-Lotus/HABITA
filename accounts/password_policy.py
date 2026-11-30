"""Temporary passwords must be replaced before anything else (SPEC-E1, section 5.4; TA10)."""

from django.shortcuts import redirect

# The only views a user with a temporary password may open.
ALLOWED_VIEW_NAMES = frozenset({"accounts:password_change", "accounts:logout"})


class PasswordChangeRequiredMiddleware:
    """Send users whose password is temporary to the change form. Place after LoginRequiredMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated or not user.must_change_password:
            return None
        if request.resolver_match.view_name in ALLOWED_VIEW_NAMES:
            return None
        return redirect("accounts:password_change")
