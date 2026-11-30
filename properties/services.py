"""Public interface of the properties app (ADR-0002).

Other apps create, update and read housing only through these functions.
Whether a housing may still be edited (only through its draft inspection) is
decided by the inspections services, not here.
"""

from dataclasses import dataclass

from django.db.models import Q

from properties.models import Housing


@dataclass(frozen=True)
class HousingSnapshot:
    """The five housing fields copied into an inspection when it is submitted (SPEC-E2, section 6.2)."""

    address: str
    neighborhood: str
    commune: int
    housing_type: str
    floors: int


def create_housing(*, created_by, address: str, neighborhood: str, commune: int, housing_type: str, floors: int) -> Housing:
    housing = Housing(
        created_by=created_by,
        address=address,
        neighborhood=neighborhood,
        commune=commune,
        housing_type=housing_type,
        floors=floors,
    )
    housing.full_clean()
    housing.save()
    return housing


def update_housing(housing: Housing, *, address: str, neighborhood: str, commune: int, housing_type: str, floors: int) -> Housing:
    housing.address = address
    housing.neighborhood = neighborhood
    housing.commune = commune
    housing.housing_type = housing_type
    housing.floors = floors
    housing.full_clean()
    housing.save(update_fields=["address", "neighborhood", "commune", "housing_type", "floors"])
    return housing


def validate_housing(housing: Housing) -> None:
    """Recheck a housing with the rules in force now (provisional value sets included); raises ValidationError."""
    housing.full_clean()


def lock_housing(housing_id: int) -> Housing:
    """Reload the stored housing, locked (SELECT ... FOR UPDATE) until the caller's transaction ends."""
    return Housing.objects.select_for_update().get(pk=housing_id)


def housing_snapshot(housing: Housing) -> HousingSnapshot:
    return HousingSnapshot(
        address=housing.address,
        neighborhood=housing.neighborhood,
        commune=housing.commune,
        housing_type=housing.housing_type,
        floors=housing.floors,
    )


def housing_text_filter(text: str, *, relation: str) -> Q:
    """Q for the related housing whose address or neighborhood contains text (case-insensitive).

    For another app's queries over its relation to Housing, so field names stay owned here.
    """
    return Q(**{f"{relation}__address__icontains": text}) | Q(**{f"{relation}__neighborhood__icontains": text})
