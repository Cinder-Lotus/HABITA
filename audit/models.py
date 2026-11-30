"""Append-only audit trail (SPEC-E1, section 7; RF-19, RNF-07).

The guarantee is application-level only: the model and its QuerySet refuse
updates and deletions. Raw SQL and privileged database access are outside
this guarantee and can still alter the table.
"""

import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

ACTION_MAX_LENGTH = 40
TARGET_TYPE_MAX_LENGTH = 100  # "app_label.model_name"
TARGET_ID_MAX_LENGTH = 64

METADATA_TEXT_MAX_LENGTH = 150
METADATA_MAX_BYTES = 1024
METADATA_SCALAR_TYPES = (str, int, bool, type(None))  # bool is an int; float is excluded


class AuditAction(models.TextChoices):
    """Closed catalog of auditable actions (SPEC-E1, section 7; SPEC-E2, section 10.2; SPEC-E3, section 14)."""

    LOGIN_SUCCEEDED = "login_succeeded", "Inicio de sesión"
    LOGIN_FAILED = "login_failed", "Intento de inicio de sesión fallido"
    LOGOUT = "logout", "Cierre de sesión"
    LOGIN_LOCKED_OUT = "login_locked_out", "Bloqueo temporal por intentos fallidos"
    VERDICT_AUTHORIZATION_GRANTED = (
        "verdict_authorization_granted",
        "Concesión de la habilitación para emitir dictámenes",
    )
    VERDICT_AUTHORIZATION_REVOKED = (
        "verdict_authorization_revoked",
        "Retiro de la habilitación para emitir dictámenes",
    )
    PASSWORD_CHANGED = "password_changed", "Cambio de contraseña por su titular"
    PASSWORD_RESET_BY_ADMIN = (
        "password_reset_by_admin",
        "Restablecimiento de contraseña por un administrador",
    )
    USER_CREATED = "user_created", "Creación de una cuenta"
    USER_ACTIVATED = "user_activated", "Activación de una cuenta"
    USER_DEACTIVATED = "user_deactivated", "Desactivación de una cuenta"
    USER_ROLE_CHANGED = "user_role_changed", "Cambio de rol de una cuenta"
    USER_PRIVILEGES_CHANGED = (
        "user_privileges_changed",
        "Cambio de privilegios de administración de una cuenta",
    )
    INSPECTION_CREATED = "inspection_created", "Creación de un borrador de inspección"
    INSPECTION_SUBMITTED = "inspection_submitted", "Presentación de una inspección"
    # SPEC-E3, section 14. Exact meanings: added = registration confirmed in the database;
    # removed = logical removal confirmed, not proof of physical deletion; downloaded = an
    # authorized explicit download was started, not proof of complete delivery;
    # consulted_by_admin = an authorized administrative read of someone else's inspection.
    EVIDENCE_ADDED = "evidence_added", "Adjunto de una evidencia"
    EVIDENCE_REMOVED = "evidence_removed", "Retirada de una evidencia"
    EVIDENCE_DOWNLOADED = "evidence_downloaded", "Inicio de la descarga de una evidencia"
    INSPECTION_CONSULTED_BY_ADMIN = "inspection_consulted_by_admin", "Consulta administrativa de una inspección ajena"


# Metadata keys approved per action. An action without an entry accepts only
# empty metadata. Add keys here only when a specification approves them; the
# producer validates the values (SPEC-E1, section 7).
ALLOWED_METADATA_FIELDS: dict[str, frozenset[str]] = {
    AuditAction.USER_ROLE_CHANGED: frozenset({"previous_role", "new_role"}),
    AuditAction.USER_PRIVILEGES_CHANGED: frozenset(
        {"previous_staff", "new_staff", "permissions_granted", "permissions_revoked"}
    ),
    # SPEC-E2, section 9: optional; events recorded by other means stay valid without it.
    # accounts.authorization accepts only its approved channel values.
    AuditAction.VERDICT_AUTHORIZATION_GRANTED: frozenset({"channel"}),
    AuditAction.VERDICT_AUTHORIZATION_REVOKED: frozenset({"channel"}),
    # SPEC-E2, section 10.2: versions and the chosen verdict only, never housing data or free text.
    AuditAction.INSPECTION_CREATED: frozenset({"catalog_version"}),
    AuditAction.INSPECTION_SUBMITTED: frozenset({"verdict", "catalog_version", "form_version"}),
    # SPEC-E3, section 14: the evidence row and its kind only; never names, descriptions,
    # paths, hashes or content. The administrative consultation carries no metadata.
    AuditAction.EVIDENCE_ADDED: frozenset({"evidence_id", "kind"}),
    AuditAction.EVIDENCE_REMOVED: frozenset({"evidence_id", "kind"}),
    AuditAction.EVIDENCE_DOWNLOADED: frozenset({"evidence_id", "kind"}),
}


class AuditEventImmutableError(Exception):
    """Raised when code tries to change or delete a recorded audit event."""


def validate_metadata(action: str, metadata) -> None:
    """Allow only approved keys holding short, flat JSON scalar values."""
    if not isinstance(metadata, dict):
        raise ValidationError("Los metadatos deben ser un objeto.")

    unapproved = set(metadata) - ALLOWED_METADATA_FIELDS.get(action, frozenset())
    if unapproved:
        raise ValidationError(
            "Campos de metadatos no aprobados para esta acción: %(fields)s.",
            params={"fields": ", ".join(sorted(map(str, unapproved)))},
        )

    for value in metadata.values():
        if not isinstance(value, METADATA_SCALAR_TYPES):
            raise ValidationError("Los metadatos solo admiten texto corto, números, booleanos o nulo.")
        if isinstance(value, str) and len(value) > METADATA_TEXT_MAX_LENGTH:
            raise ValidationError("Un valor de los metadatos supera la longitud permitida.")

    if len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > METADATA_MAX_BYTES:
        raise ValidationError("Los metadatos superan el tamaño permitido.")


class AuditEventQuerySet(models.QuerySet):
    """Refuses bulk operations that would alter events or skip their validation."""

    def update(self, **kwargs):
        raise AuditEventImmutableError("Los eventos de auditoría no se pueden modificar.")

    def delete(self):
        raise AuditEventImmutableError("Los eventos de auditoría no se pueden borrar.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AuditEventImmutableError("Los eventos de auditoría no se pueden modificar.")

    def bulk_create(self, objs, *args, **kwargs):
        raise AuditEventImmutableError("Registra los eventos uno a uno con audit.services.record_event.")


class AuditEvent(models.Model):
    """One auditable action. Created through audit.services.record_event."""

    occurred_at = models.DateTimeField("fecha y hora", auto_now_add=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        null=True,
        blank=True,
        # Keeps the trail attributable: accounts with events are deactivated, not deleted.
        on_delete=models.PROTECT,
        related_name="+",
    )
    action = models.CharField("acción", max_length=ACTION_MAX_LENGTH, choices=AuditAction.choices)
    target_type = models.CharField("tipo de objeto", max_length=TARGET_TYPE_MAX_LENGTH, blank=True)
    target_id = models.CharField("identificador del objeto", max_length=TARGET_ID_MAX_LENGTH, blank=True)
    source_ip = models.GenericIPAddressField("dirección IP de origen", null=True, blank=True)
    metadata = models.JSONField("metadatos", default=dict, blank=True)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        verbose_name = "evento de auditoría"
        verbose_name_plural = "eventos de auditoría"
        ordering = ["-occurred_at", "-id"]
        indexes = [
            # Chronological listing of the trail.
            models.Index(fields=["occurred_at"], name="audit_event_occurred_at_idx"),
            # History of one object, in order.
            models.Index(
                fields=["target_type", "target_id", "occurred_at"], name="audit_event_target_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(action__in=AuditAction.values),
                name="audit_event_action_valid",
                violation_error_message="La acción de auditoría no es válida.",
            ),
            models.CheckConstraint(
                condition=models.Q(target_type="", target_id="")
                | (~models.Q(target_type="") & ~models.Q(target_id="")),
                name="audit_event_target_complete",
                violation_error_message="El objeto afectado necesita tipo e identificador.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_action_display()} ({self.occurred_at:%Y-%m-%d %H:%M})"

    def clean(self) -> None:
        try:
            validate_metadata(self.action, self.metadata)
        except ValidationError as error:
            raise ValidationError({"metadata": error.messages}) from error

    def save(self, *args, **kwargs) -> None:
        # Validating on every insert means objects.create() cannot bypass the
        # catalog or the metadata allowlist.
        if not self._state.adding:
            raise AuditEventImmutableError("Los eventos de auditoría no se pueden modificar.")
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditEventImmutableError("Los eventos de auditoría no se pueden borrar.")
