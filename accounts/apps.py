from django.apps import AppConfig
from django.contrib.admin import apps as admin_apps


class AccountsConfig(AppConfig):
    """User accounts, roles and technical authorization."""

    default = True
    name = "accounts"
    verbose_name = "Cuentas de usuario"

    def ready(self) -> None:
        from . import signals  # noqa: F401  (connects the audit receivers)


class HabitaAdminConfig(admin_apps.AdminConfig):
    """django.contrib.admin using HABITA's admin site (SPEC-E1, TA12)."""

    default = False  # listed explicitly in INSTALLED_APPS; AccountsConfig stays the app's default
    default_site = "accounts.admin_site.HabitaAdminSite"
