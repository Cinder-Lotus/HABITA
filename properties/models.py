"""Housing identity and reference data (SPEC-E2, section 5.2; ADR-0002).

The database enforces only invariants (non-blank text, commune and floors of
at least 1). The provisional value sets of section 5.3 are application
validation: changing them only produces a migration without SQL.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from accounts.models import HAS_VISIBLE_CHARACTER, validate_not_blank
from properties.choices import (
    ADDRESS_MAX_LENGTH,
    COMMUNE_VALIDATORS,
    FLOOR_VALIDATORS,
    HOUSING_TYPE_MAX_LENGTH,
    NEIGHBORHOOD_MAX_LENGTH,
    HousingType,
)


class Housing(models.Model):
    address = models.CharField("dirección", max_length=ADDRESS_MAX_LENGTH, validators=[validate_not_blank])
    neighborhood = models.CharField("barrio", max_length=NEIGHBORHOOD_MAX_LENGTH, validators=[validate_not_blank])
    commune = models.SmallIntegerField("comuna", validators=COMMUNE_VALIDATORS)
    housing_type = models.CharField("tipo de vivienda", max_length=HOUSING_TYPE_MAX_LENGTH, choices=HousingType.choices)
    floors = models.SmallIntegerField("número de pisos", validators=FLOOR_VALIDATORS)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="registrada por"
    )
    created_at = models.DateTimeField("registrada el", auto_now_add=True)

    class Meta:
        verbose_name = "vivienda"
        verbose_name_plural = "viviendas"
        constraints = [
            models.CheckConstraint(
                condition=Q(address__regex=HAS_VISIBLE_CHARACTER), name="properties_housing_address_not_blank"
            ),
            models.CheckConstraint(
                condition=Q(neighborhood__regex=HAS_VISIBLE_CHARACTER),
                name="properties_housing_neighborhood_not_blank",
            ),
            models.CheckConstraint(condition=Q(commune__gte=1), name="properties_housing_commune_positive"),
            models.CheckConstraint(condition=Q(floors__gte=1), name="properties_housing_floors_positive"),
        ]

    def __str__(self) -> str:
        return self.address

    def clean(self) -> None:
        self.address = self.address.strip()
        self.neighborhood = self.neighborhood.strip()
