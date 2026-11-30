from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from django.core.exceptions import ValidationError

from . import login_throttling


class LoginForm(AuthenticationForm):
    """Login with one generic error (SPEC-E1, CA-E1-02, 03).

    The message never reveals whether the username exists or the account is
    inactive. Django's ModelBackend rejects inactive accounts before the
    form's own inactive check, so only invalid_login is ever shown.
    """

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Nombre de usuario o contraseña incorrectos.",
        # Same for existing and unknown usernames: it reveals only that this
        # username and address pair had too many failures.
        "locked_out": "Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.",
    }

    def get_invalid_login_error(self):
        if login_throttling.was_locked_out(self.request):
            return ValidationError(self.error_messages["locked_out"], code="locked_out")
        return super().get_invalid_login_error()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_fields(self)


class AccountPasswordChangeForm(PasswordChangeForm):
    """Change by the holder (SPEC-E1, section 5.4).

    Django's validators enforce the 12-character policy. This form also
    rejects reusing the current (for example temporary) password and clears
    the temporary-password flag when the change is saved.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_fields(self)

    def clean(self):
        cleaned_data = super().clean()
        new_password = cleaned_data.get("new_password2")
        if new_password and "new_password2" not in self.errors and self.user.check_password(new_password):
            self.add_error(
                "new_password2",
                ValidationError(
                    "La nueva contraseña debe ser distinta de la actual.", code="password_unchanged"
                ),
            )
        return cleaned_data

    def save(self, commit=True):
        self.user.must_change_password = False
        return super().save(commit=commit)


def _style_fields(form) -> None:
    for field in form.fields.values():
        field.widget.attrs["class"] = "field-input"
