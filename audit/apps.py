from django.apps import AppConfig


class AuditConfig(AppConfig):
    """Append-only audit trail of security-relevant actions."""

    name = "audit"
    verbose_name = "Auditoría"
