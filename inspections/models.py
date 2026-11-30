"""Inspection domain models (SPEC-E2, sections 5.2, 5.4 and 7).

Invariants that fit in a row are database constraints. Rules that span rows
or depend on the catalog are model validation (``full_clean``); completeness
at submission, local dates, authorization and locking belong to the domain
services.

Submitted inspections and their parts are immutable through the
application (RN-11): saves, deletes and bulk writes that would touch them
raise ``InspectionImmutableError``. Like the audit trail of E1, this is an
application-level guarantee; the services add row locking on top of it.
"""

from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.db.models import Q
from django.utils import timezone

from accounts.models import HAS_VISIBLE_CHARACTER, validate_not_blank
from inspections import catalog, evidence_storage
from inspections.catalog import FindingCategory, Severity
from properties.choices import (
    ADDRESS_MAX_LENGTH,
    COMMUNE_MIN,
    FLOORS_MIN,
    HOUSING_TYPE_MAX_LENGTH,
    NEIGHBORHOOD_MAX_LENGTH,
)

CODE_PREFIX = "INS"
CODE_MAX_LENGTH = 20
VERSION_MAX_LENGTH = 20
CHOICE_MAX_LENGTH = 20


@dataclass(frozen=True)
class FormVersion:
    """A version of the inspection form (SPEC-E3, section 8.2). Progress values mean steps of that version."""

    steps: int
    has_evidence_step: bool


# 2026.1: the five steps of SPEC-E2 (historical); 2026.2: six steps with "Evidencias" as step 3.
FORM_VERSIONS = {"2026.1": FormVersion(steps=5, has_evidence_step=False), "2026.2": FormVersion(steps=6, has_evidence_step=True)}
LAST_FORM_STEP = FORM_VERSIONS["2026.2"].steps  # drafts always follow the current six-step form
LOCATION_MAX_LENGTH = 200
FINDING_CODE_MAX_LENGTH = 80
FINDING_DETAIL_MAX_LENGTH = 300
INSURER_MAX_LENGTH = 150

IMMUTABLE_MESSAGE = "Una inspección presentada y sus partes no se pueden modificar ni borrar."


class InspectionStatus(models.TextChoices):
    """Process state. Review states (RF-20) are added only with their workflow."""

    DRAFT = "draft", "Borrador"
    SUBMITTED = "submitted", "Presentada"


class Verdict(models.TextChoices):
    """Habitability verdict chosen by the inspector (RN-03, RN-04)."""

    HABITABLE = "habitable", "Habitable"
    HABITABLE_AT_RISK = "habitable_at_risk", "Habitable en riesgo"
    NOT_HABITABLE = "not_habitable", "No habitable"


class ElementCondition(models.TextChoices):
    DAMAGED = "damaged", "Con daños"
    NO_DAMAGE_OBSERVED = "no_damage_observed", "Sin daños observados"


class InsuranceStatus(models.TextChoices):
    YES = "yes", "Sí"
    NO = "no", "No"
    UNKNOWN = "unknown", "No se sabe"


class InspectionImmutableError(Exception):
    """A submitted inspection, or one of its parts, cannot change through the application (RN-11)."""


def format_inspection_code(year: int, number: int) -> str:
    return f"{CODE_PREFIX}-{year}-{number:06d}"


def _not_blank(name: str, field: str) -> models.CheckConstraint:
    return models.CheckConstraint(condition=Q(**{f"{field}__regex": HAS_VISIBLE_CHARACTER}), name=name)


class SubmittedGuardQuerySet(models.QuerySet):
    """Rejects bulk writes that would touch a submitted inspection.

    ``model.INSPECTION_STATUS_LOOKUP`` is the path from the model to the
    status of the inspection it belongs to.
    """

    def _reject_if_submitted(self) -> None:
        lookup = {self.model.INSPECTION_STATUS_LOOKUP: InspectionStatus.SUBMITTED}
        if self.filter(**lookup).exists():
            raise InspectionImmutableError(IMMUTABLE_MESSAGE)

    def update(self, **kwargs):
        self._reject_if_submitted()
        return super().update(**kwargs)

    def delete(self):
        self._reject_if_submitted()
        return super().delete()

    def bulk_update(self, objs, fields, batch_size=None):
        self.filter(pk__in=[obj.pk for obj in objs])._reject_if_submitted()
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def bulk_create(self, objs, *args, **kwargs):
        raise InspectionImmutableError("Guarda las inspecciones y sus partes una a una para que se validen.")


class InspectionQuerySet(SubmittedGuardQuerySet):
    def delete(self):
        raise InspectionImmutableError("Las inspecciones no se borran (RN-11; el borrado de borradores está diferido).")


class Inspection(models.Model):
    INSPECTION_STATUS_LOOKUP = "status"

    code = models.CharField("código", max_length=CODE_MAX_LENGTH, unique=True, editable=False)
    housing = models.ForeignKey(
        "properties.Housing", on_delete=models.PROTECT, related_name="+", verbose_name="vivienda"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="autor"
    )
    status = models.CharField(
        "estado", max_length=CHOICE_MAX_LENGTH, choices=InspectionStatus.choices, default=InspectionStatus.DRAFT
    )
    inspection_date = models.DateField("fecha de inspección")
    verdict = models.CharField("veredicto", max_length=CHOICE_MAX_LENGTH, choices=Verdict.choices, null=True, blank=True)
    observations = models.TextField("observaciones", blank=True)
    recommendations = models.TextField("recomendaciones", blank=True)
    no_damage_justification = models.TextField("justificación de ausencia de daños", blank=True)
    catalog_version = models.CharField("versión del catálogo", max_length=VERSION_MAX_LENGTH)
    form_version = models.CharField("versión del formulario", max_length=VERSION_MAX_LENGTH, blank=True)
    # Housing data copied at submission, so later housing changes never alter it (section 6.2).
    snapshot_address = models.CharField("dirección registrada", max_length=ADDRESS_MAX_LENGTH, blank=True)
    snapshot_neighborhood = models.CharField("barrio registrado", max_length=NEIGHBORHOOD_MAX_LENGTH, blank=True)
    snapshot_commune = models.SmallIntegerField("comuna registrada", null=True, blank=True)
    snapshot_housing_type = models.CharField("tipo de vivienda registrado", max_length=HOUSING_TYPE_MAX_LENGTH, blank=True)
    snapshot_floors = models.SmallIntegerField("pisos registrados", null=True, blank=True)
    last_completed_step = models.SmallIntegerField("último paso completado", default=0)
    created_at = models.DateTimeField("creada el", default=timezone.now, editable=False)
    updated_at = models.DateTimeField("modificada el", auto_now=True)
    submitted_at = models.DateTimeField("presentada el", null=True, blank=True)

    objects = InspectionQuerySet.as_manager()

    class Meta:
        verbose_name = "inspección"
        verbose_name_plural = "inspecciones"
        # Granted only directly, by a superuser, to ordinary administrators (SPEC-E3, section 11.2).
        permissions = [("view_all_inspections", "Consultar las inspecciones presentadas de todos los funcionarios")]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=InspectionStatus.values), name="inspections_inspection_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(verdict__isnull=True) | Q(verdict__in=Verdict.values),
                name="inspections_inspection_verdict_valid",
            ),
            models.CheckConstraint(
                condition=Q(status=InspectionStatus.DRAFT) | Q(verdict__isnull=False),
                name="inspections_inspection_submitted_has_verdict",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=InspectionStatus.DRAFT, submitted_at__isnull=True)
                    | Q(status=InspectionStatus.SUBMITTED, submitted_at__isnull=False)
                ),
                name="inspections_inspection_submitted_at_matches_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=InspectionStatus.DRAFT, form_version="")
                    | Q(status=InspectionStatus.SUBMITTED, form_version__regex=HAS_VISIBLE_CHARACTER)
                ),
                name="inspections_inspection_form_version_matches_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=InspectionStatus.DRAFT,
                        snapshot_address="",
                        snapshot_neighborhood="",
                        snapshot_commune__isnull=True,
                        snapshot_housing_type="",
                        snapshot_floors__isnull=True,
                    )
                    # Same invariants as Housing; isnull=False is needed because a
                    # comparison with NULL is NULL, and CHECK accepts NULL.
                    | Q(
                        status=InspectionStatus.SUBMITTED,
                        snapshot_address__regex=HAS_VISIBLE_CHARACTER,
                        snapshot_neighborhood__regex=HAS_VISIBLE_CHARACTER,
                        snapshot_commune__isnull=False,
                        snapshot_commune__gte=COMMUNE_MIN,
                        snapshot_housing_type__regex=HAS_VISIBLE_CHARACTER,
                        snapshot_floors__isnull=False,
                        snapshot_floors__gte=FLOORS_MIN,
                    )
                ),
                name="inspections_inspection_snapshot_matches_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=InspectionStatus.DRAFT)
                    | Q(
                        observations__regex=HAS_VISIBLE_CHARACTER,
                        recommendations__regex=HAS_VISIBLE_CHARACTER,
                    )
                ),
                name="inspections_inspection_submitted_has_texts",
            ),
            _not_blank("inspections_inspection_catalog_version_not_blank", "catalog_version"),
            models.CheckConstraint(
                condition=Q(last_completed_step__gte=0, last_completed_step__lte=LAST_FORM_STEP),
                name="inspections_inspection_last_completed_step_range",
            ),
        ]

    def __str__(self) -> str:
        return self.code

    def clean(self) -> None:
        try:
            catalog.get_catalog(self.catalog_version)
        except catalog.UnknownCatalogVersion:
            raise ValidationError({"catalog_version": "La versión del catálogo no existe."}) from None

    def save(self, *args, **kwargs) -> None:
        if self._state.adding:
            self._assign_code()
        else:
            Inspection.objects.filter(pk=self.pk)._reject_if_submitted()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise InspectionImmutableError("Las inspecciones no se borran (RN-11; el borrado de borradores está diferido).")

    def _assign_code(self) -> None:
        """Take the next value of the primary key identity sequence: concurrency-safe, gaps allowed (section 5.4)."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT nextval(pg_get_serial_sequence(%s, %s))", [self._meta.db_table, self._meta.pk.column]
            )
            self.pk = cursor.fetchone()[0]
        self.code = format_inspection_code(timezone.localtime(self.created_at).year, self.pk)


class InspectionPart(models.Model):
    """A row that belongs to one inspection and freezes with it."""

    class Meta:
        abstract = True

    def _inspection_id(self) -> int:
        raise NotImplementedError

    def _reject_if_part_of_submitted(self) -> None:
        if Inspection.objects.filter(pk=self._inspection_id(), status=InspectionStatus.SUBMITTED).exists():
            raise InspectionImmutableError(IMMUTABLE_MESSAGE)
        if not self._state.adding:
            # Also covers a part whose stored inspection differs from the one assigned now.
            type(self).objects.filter(pk=self.pk)._reject_if_submitted()

    def save(self, *args, **kwargs) -> None:
        self._reject_if_part_of_submitted()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._reject_if_part_of_submitted()
        return super().delete(*args, **kwargs)


class InspectionElement(InspectionPart):
    INSPECTION_STATUS_LOOKUP = "inspection__status"

    inspection = models.ForeignKey(
        Inspection, on_delete=models.PROTECT, related_name="elements", verbose_name="inspección"
    )
    element_type = models.CharField("tipo de elemento", max_length=CHOICE_MAX_LENGTH)
    condition = models.CharField("condición", max_length=CHOICE_MAX_LENGTH, choices=ElementCondition.choices)
    location = models.CharField("ubicación", max_length=LOCATION_MAX_LENGTH, validators=[validate_not_blank])
    severity = models.CharField("severidad", max_length=CHOICE_MAX_LENGTH, choices=Severity.choices, null=True, blank=True)
    description = models.TextField("descripción", validators=[validate_not_blank])
    position = models.PositiveSmallIntegerField("orden")

    objects = SubmittedGuardQuerySet.as_manager()

    class Meta:
        verbose_name = "elemento evaluado"
        verbose_name_plural = "elementos evaluados"
        ordering = ["position", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(condition__in=ElementCondition.values), name="inspections_element_condition_valid"
            ),
            models.CheckConstraint(
                condition=(
                    # severity IN (...) is NULL for a null severity, and CHECK accepts NULL.
                    Q(condition=ElementCondition.DAMAGED, severity__isnull=False, severity__in=Severity.values)
                    | Q(condition=ElementCondition.NO_DAMAGE_OBSERVED, severity__isnull=True)
                ),
                name="inspections_element_severity_matches_condition",
            ),
            _not_blank("inspections_element_location_not_blank", "location"),
            _not_blank("inspections_element_description_not_blank", "description"),
        ]

    def __str__(self) -> str:
        return self.location

    def _inspection_id(self) -> int:
        return self.inspection_id

    def clean(self) -> None:
        try:
            catalog.validate_element_type(self.inspection.catalog_version, self.element_type)
        except ValidationError as error:
            raise ValidationError({"element_type": error.messages}) from error


class Finding(InspectionPart):
    INSPECTION_STATUS_LOOKUP = "element__inspection__status"

    element = models.ForeignKey(
        InspectionElement, on_delete=models.CASCADE, related_name="findings", verbose_name="elemento"
    )
    category = models.CharField("categoría", max_length=CHOICE_MAX_LENGTH, choices=FindingCategory.choices)
    code = models.CharField("código del catálogo", max_length=FINDING_CODE_MAX_LENGTH)
    detail = models.CharField("detalle", max_length=FINDING_DETAIL_MAX_LENGTH, blank=True)

    objects = SubmittedGuardQuerySet.as_manager()

    class Meta:
        verbose_name = "hallazgo"
        verbose_name_plural = "hallazgos"
        constraints = [
            models.CheckConstraint(
                condition=Q(category__in=FindingCategory.values), name="inspections_finding_category_valid"
            ),
            models.UniqueConstraint(fields=["element", "code"], name="inspections_finding_unique_code_per_element"),
        ]

    def __str__(self) -> str:
        return self.code

    def _inspection_id(self) -> int:
        return self.element.inspection_id

    def clean(self) -> None:
        if self.element.condition != ElementCondition.DAMAGED:
            raise ValidationError("Solo un elemento con daños puede tener hallazgos.", code="element_without_damage")
        catalog.validate_finding(
            self.element.inspection.catalog_version, self.element.element_type, self.category, self.code, self.detail
        )


class InsuranceInfo(InspectionPart):
    INSPECTION_STATUS_LOOKUP = "inspection__status"

    inspection = models.OneToOneField(
        Inspection, on_delete=models.PROTECT, related_name="insurance", verbose_name="inspección"
    )
    status = models.CharField("¿tiene seguro?", max_length=CHOICE_MAX_LENGTH, choices=InsuranceStatus.choices)
    insurer = models.CharField("aseguradora", max_length=INSURER_MAX_LENGTH, blank=True)
    notes = models.TextField("notas", blank=True)

    objects = SubmittedGuardQuerySet.as_manager()

    class Meta:
        verbose_name = "información de seguro"
        verbose_name_plural = "información de seguros"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=InsuranceStatus.values), name="inspections_insurance_status_valid"
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=InsuranceStatus.YES, insurer__regex=HAS_VISIBLE_CHARACTER)
                    | Q(status__in=[InsuranceStatus.NO, InsuranceStatus.UNKNOWN], insurer="")
                ),
                name="inspections_insurance_insurer_matches_status",
            ),
        ]

    def __str__(self) -> str:
        return self.get_status_display()

    def _inspection_id(self) -> int:
        return self.inspection_id



class EvidenceKind(models.TextChoices):
    PHOTO = "photo", "Foto"
    VIDEO = "video", "Video"


# Database patterns of SPEC-E3, section 5.1. PostgreSQL's ~ operator anchors with ^ and $;
# "$" there matches only at the very end, unlike Python's re, so "key\n" is rejected.
STORAGE_KEY_DB_PATTERN = r"^evidence/[0-9]{4}/[0-9]{2}/[0-9a-f]{32}\.(jpg|png|webp|mp4)$"
SHA256_DB_PATTERN = r"^[0-9a-f]{64}$"
CONTENT_TYPE_MAX_LENGTH = 50
STORAGE_KEY_MAX_LENGTH = 100
SHA256_LENGTH = 64
ORIGINAL_NAME_MAX_LENGTH = 255
EVIDENCE_DESCRIPTION_MAX_LENGTH = 500


class InspectionEvidence(InspectionPart):
    """A photo or video attached to an evaluated element (SPEC-E3, section 5.1; RN-06).

    The inspection and its author are derived from the element, never stored
    again. A row exists only once its file has been written by the evidence
    storage; creating both together is the evidence service's job (E3-TA7).
    """

    INSPECTION_STATUS_LOOKUP = "element__inspection__status"

    # No index of its own: the unique (element, sha256) index starts with this column.
    element = models.ForeignKey(
        InspectionElement, on_delete=models.PROTECT, related_name="evidence", verbose_name="elemento", db_index=False
    )
    kind = models.CharField("tipo", max_length=CHOICE_MAX_LENGTH, choices=EvidenceKind.choices)
    content_type = models.CharField("tipo de contenido", max_length=CONTENT_TYPE_MAX_LENGTH)
    storage_key = models.CharField("clave de almacenamiento", max_length=STORAGE_KEY_MAX_LENGTH)
    size_bytes = models.BigIntegerField("tamaño en bytes")
    sha256 = models.CharField("SHA-256", max_length=SHA256_LENGTH)
    original_name = models.CharField("nombre original", max_length=ORIGINAL_NAME_MAX_LENGTH)
    description = models.CharField("descripción", max_length=EVIDENCE_DESCRIPTION_MAX_LENGTH, blank=True)
    created_at = models.DateTimeField("creada el", default=timezone.now, editable=False)

    objects = SubmittedGuardQuerySet.as_manager()

    class Meta:
        verbose_name = "evidencia"
        verbose_name_plural = "evidencias"
        ordering = ["created_at", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=EvidenceKind.values), name="inspections_evidence_kind_valid"),
            models.CheckConstraint(
                condition=(
                    Q(kind=EvidenceKind.PHOTO, content_type__startswith="image/")
                    | Q(kind=EvidenceKind.VIDEO, content_type__startswith="video/")
                ),
                name="inspections_evidence_content_type_matches_kind",
            ),
            models.CheckConstraint(
                condition=Q(storage_key__regex=STORAGE_KEY_DB_PATTERN), name="inspections_evidence_storage_key_pattern"
            ),
            models.CheckConstraint(condition=Q(size_bytes__gt=0), name="inspections_evidence_size_positive"),
            models.CheckConstraint(condition=Q(sha256__regex=SHA256_DB_PATTERN), name="inspections_evidence_sha256_hex"),
            models.UniqueConstraint(fields=["element", "sha256"], name="inspections_evidence_unique_content_per_element"),
            # A constraint rather than unique=True, which would add a LIKE index no query needs.
            models.UniqueConstraint(fields=["storage_key"], name="inspections_evidence_unique_storage_key"),
        ]

    def __str__(self) -> str:
        return self.original_name

    def _inspection_id(self) -> int:
        return self.element.inspection_id

    def clean(self) -> None:
        """Rules the database cannot express: the approved types and the key extension of the type."""
        extension = evidence_storage.EXTENSION_BY_CONTENT_TYPE.get(self.content_type)
        if extension is None:
            raise ValidationError({"content_type": "El tipo de contenido no está en la lista blanca de evidencias."})
        if not self.storage_key.endswith(f".{extension}"):
            raise ValidationError({"storage_key": "La extensión de la clave no corresponde al tipo de contenido."})
