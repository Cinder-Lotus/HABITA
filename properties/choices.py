"""Provisional housing values (SPEC-E2, section 5.3).

Taken from the HTML prototype for the academic MVP; they are not approved
institutional criteria. Communes 1 to 22 leave out Cali's rural area and
corregimientos, and the 100-floor maximum is a provisional application
validation. These sets are validated in the application, not in the
database: changing them only produces a migration without SQL.
"""

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

ADDRESS_MAX_LENGTH = 200
NEIGHBORHOOD_MAX_LENGTH = 100
HOUSING_TYPE_MAX_LENGTH = 20
COMMUNE_MIN, COMMUNE_MAX = 1, 22
FLOORS_MIN, FLOORS_MAX = 1, 100


class HousingType(models.TextChoices):
    HOUSE = "house", "Casa"
    APARTMENT = "apartment", "Apartamento"
    BUILDING = "building", "Edificio"
    OTHER = "other", "Otro"


COMMUNE_VALIDATORS = [
    MinValueValidator(COMMUNE_MIN, message="La comuna debe estar entre 1 y 22."),
    MaxValueValidator(COMMUNE_MAX, message="La comuna debe estar entre 1 y 22."),
]
FLOOR_VALIDATORS = [
    MinValueValidator(FLOORS_MIN, message="El número de pisos debe estar entre 1 y 100."),
    MaxValueValidator(FLOORS_MAX, message="El número de pisos debe estar entre 1 y 100."),
]
