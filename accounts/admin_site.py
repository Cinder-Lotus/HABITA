"""Django admin site for HABITA (SPEC-E1, section 5.4; TA12).

Access requires an active account that is both staff and in the
administrator role ("administrador autorizado"); is_staff or is_superuser
alone never stand in for the role. Model permissions still decide what each
administrator can do inside the admin.

The admin has no login page of its own: signing in always goes through the
application's login view, which is throttled (TA8), audited (TA6) and runs
inside transaction.atomic as login throttling requires. Password changes go
through the application's form (TA10).
"""

from functools import update_wrapper

from django.contrib import admin
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme

from .models import UserRole


def has_admin_access(user) -> bool:
    """Active, staff and in the administrator role: the admin access rule."""
    return user.is_authenticated and user.is_active and user.is_staff and user.role == UserRole.ADMINISTRATOR


class HabitaAdminSite(admin.AdminSite):
    site_header = "Administración de Habita"
    site_title = "Administración de Habita"
    index_title = "Gestión de la plataforma"

    def has_permission(self, request) -> bool:
        return has_admin_access(request.user)

    def admin_view(self, view, cacheable=False):
        wrapped = super().admin_view(view, cacheable)

        def inner(request, *args, **kwargs):
            # Anonymous visitors go straight to the application login; signed-in
            # users without access get a 403 instead of a login page they have
            # already passed.
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not self.has_permission(request):
                raise PermissionDenied
            return wrapped(request, *args, **kwargs)

        return update_wrapper(inner, wrapped)

    def get_urls(self):
        urls = super().get_urls()
        # Django points LoginRequiredMiddleware at the admin's own login page
        # for site-wide views; None makes it use settings.LOGIN_URL instead.
        for pattern in urls:
            callback = getattr(pattern, "callback", None)
            if getattr(callback, "login_url", None) is not None:
                callback.login_url = None
        return urls

    @login_not_required
    def login(self, request, extra_context=None):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_permission(request):
            raise PermissionDenied
        next_url = request.GET.get(REDIRECT_FIELD_NAME)
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        return redirect("admin:index")

    def password_change(self, request, extra_context=None):
        return redirect("accounts:password_change")
