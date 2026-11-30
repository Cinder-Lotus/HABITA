from django.contrib.auth import views as auth_views
from django.db import transaction
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView

from audit.models import AuditAction
from audit.services import record_event

from .authorization import can_issue_verdicts
from .forms import AccountPasswordChangeForm, LoginForm


# Atomic: the login or logout, its side effects (last_login) and its audit
# event commit together. If auditing fails the request fails and the session
# middleware does not store the new session for an error response.
@method_decorator(transaction.atomic, name="dispatch")
class LoginView(auth_views.LoginView):
    form_class = LoginForm
    template_name = "accounts/login.html"
    redirect_authenticated_user = True


@method_decorator(transaction.atomic, name="dispatch")
class LogoutView(auth_views.LogoutView):
    """POST only, as in Django's LogoutView."""


@method_decorator(transaction.atomic, name="dispatch")
class PasswordChangeView(auth_views.PasswordChangeView):
    """Change by the holder. The new password and its audit event commit together."""

    form_class = AccountPasswordChangeForm
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("core:home")

    def form_valid(self, form):
        response = super().form_valid(form)  # saves and keeps the session valid
        record_event(AuditAction.PASSWORD_CHANGED, actor=form.user, request=self.request)
        return response


class ProfileView(TemplateView):
    """The signed-in user's own profile, read only (SPEC-E1, TA11; CA-E1-14, 15, 16).

    It takes no identifier: it always shows request.user, so no parameter
    can open someone else's profile. GET only.
    """

    template_name = "accounts/profile.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_issue_verdicts"] = can_issue_verdicts(self.request.user)
        return context
