"""Versioned damage catalog (SPEC-E2, sections 5.5 and 5.6).

Provisional and orientative catalog for the academic MVP: labels come from
the HTML prototype and are not official structural engineering criteria
(institutional question 3 is pending).

A published version is immutable and is never removed while anything
refers to it: a change means a new version. Drafts keep the version they
were created with, and stored finding codes are always resolved through the
version recorded on their inspection, so a newer catalog never reinterprets
historical findings. Managing catalogs in the database is RF-22 (P2).
"""

from dataclasses import dataclass
from types import MappingProxyType

from django.core.exceptions import ValidationError
from django.db import models

CURRENT_CATALOG_VERSION = "2026.1"
OTHER_SLUG = "other"


class FindingCategory(models.TextChoices):
    DAMAGE = "damage", "Daño"
    CRACK = "crack", "Grieta"


class Severity(models.TextChoices):
    """Severity observed in an element with damage (RN-05)."""

    MINOR = "minor", "Leve"
    MODERATE = "moderate", "Moderada"
    SEVERE = "severe", "Grave"


class UnknownCatalogVersion(LookupError):
    """The requested catalog version was never published."""


@dataclass(frozen=True)
class CatalogOption:
    code: str
    category: str
    label: str
    requires_detail: bool


@dataclass(frozen=True)
class ElementType:
    code: str
    label: str
    options: tuple[CatalogOption, ...]

    def option(self, code: str) -> CatalogOption | None:
        return next((option for option in self.options if option.code == code), None)


@dataclass(frozen=True)
class Catalog:
    version: str
    element_types: tuple[ElementType, ...]

    def element_type(self, code: str) -> ElementType | None:
        return next((element for element in self.element_types if element.code == code), None)


def _element(code: str, label: str, damages: list[tuple[str, str]], cracks: list[tuple[str, str]]) -> ElementType:
    options = tuple(
        CatalogOption(
            code=f"{code}.{category}.{slug}",
            category=category,
            label=option_label,
            requires_detail=slug == OTHER_SLUG,
        )
        for category, entries in ((FindingCategory.DAMAGE.value, damages), (FindingCategory.CRACK.value, cracks))
        for slug, option_label in entries
    )
    return ElementType(code=code, label=label, options=options)


_CATALOG_2026_1 = Catalog(
    version="2026.1",
    element_types=(
        _element(
            "foundation",
            "Cimientos",
            damages=[
                ("settlement", "Asentamiento o hundimiento observado"),
                ("uneven_or_displaced", "Desnivel o desplazamiento visible"),
                ("separation_from_structure", "Separación entre cimiento y estructura"),
                ("loss_of_bearing_soil", "Pérdida de suelo de apoyo / socavación"),
                ("concrete_disintegration", "Desprendimiento o desintegración del concreto"),
                ("exposed_reinforcement", "Refuerzo expuesto"),
                ("reinforcement_corrosion", "Corrosión visible del refuerzo"),
                ("moisture", "Humedad o filtraciones"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("longitudinal", "Grieta longitudinal en cimiento"),
                ("transverse", "Grieta transversal en cimiento"),
                ("diagonal", "Grieta diagonal en cimiento"),
                ("foundation_column_joint", "Grieta en unión entre cimiento y columna"),
                ("ground_opening", "Abertura o grieta en el terreno junto al cimiento"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
        _element(
            "column",
            "Columnas o castillos",
            damages=[
                ("cover_spalling", "Desprendimiento del recubrimiento"),
                ("crushed_concrete", "Concreto aplastado o disgregado"),
                ("exposed_reinforcement", "Refuerzo expuesto"),
                ("reinforcement_corrosion", "Corrosión visible del refuerzo"),
                ("buckled_bars", "Barras dobladas o pandeadas"),
                ("tilt_or_displacement", "Inclinación o desplazamiento visible"),
                ("joint_separation", "Separación en unión con viga o muro"),
                ("visible_rupture", "Rotura visible del elemento"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("vertical", "Grieta vertical / longitudinal"),
                ("horizontal", "Grieta horizontal / transversal"),
                ("diagonal", "Grieta diagonal"),
                ("x_shaped", "Grietas cruzadas en X"),
                ("beam_column_joint", "Grieta en nudo viga-columna"),
                ("along_reinforcement", "Grieta junto a barras de refuerzo"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
        _element(
            "beam",
            "Vigas",
            damages=[
                ("cover_spalling", "Desprendimiento del recubrimiento"),
                ("crushed_concrete", "Concreto aplastado o disgregado"),
                ("exposed_reinforcement", "Refuerzo expuesto"),
                ("reinforcement_corrosion", "Corrosión visible del refuerzo"),
                ("deflection", "Deformación o flecha visible"),
                ("deformed_bars_or_stirrups", "Barras o estribos deformados / rotos"),
                ("support_displacement", "Separación o desplazamiento en apoyo"),
                ("visible_rupture", "Rotura visible del elemento"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("vertical_in_span", "Grieta vertical en el tramo"),
                ("diagonal_near_support", "Grieta diagonal cerca del apoyo"),
                ("longitudinal", "Grieta longitudinal a lo largo de la viga"),
                ("multiple_faces", "Grietas en varias caras"),
                ("beam_column_joint", "Grieta en unión viga-columna"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
        _element(
            "wall",
            "Muros",
            damages=[
                ("material_detachment", "Desprendimiento de material"),
                ("broken_units", "Rotura de ladrillos o bloques"),
                ("mortar_joint_separation", "Separación de juntas de mortero"),
                ("separation_from_adjacent", "Separación de columna, viga o muro contiguo"),
                ("bulging_or_leaning", "Abombamiento o desplome"),
                ("out_of_plane_displacement", "Desplazamiento fuera del plano"),
                ("partial_collapse", "Colapso parcial"),
                ("moisture", "Humedad o filtraciones"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("vertical", "Grietas verticales"),
                ("horizontal", "Grietas horizontales"),
                ("diagonal", "Grietas diagonales"),
                ("stepped_joints", "Grietas escalonadas en juntas"),
                ("x_shaped", "Grietas cruzadas en X"),
                ("opening_corners", "Grietas en esquinas de puertas o ventanas"),
                ("wall_intersection", "Grietas en encuentro entre muros"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
        _element(
            "slab",
            "Losas",
            damages=[
                ("cover_spalling", "Desprendimiento del recubrimiento"),
                ("exposed_reinforcement", "Refuerzo expuesto"),
                ("reinforcement_corrosion", "Corrosión visible del refuerzo"),
                ("deformation_or_sagging", "Deformación o hundimiento visible"),
                ("uneven_panels", "Desnivel entre paños"),
                ("separation_from_supports", "Separación respecto a vigas o muros"),
                ("local_rupture_at_support", "Rotura local o pérdida de material en apoyo"),
                ("moisture", "Humedad o filtraciones"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("longitudinal", "Grieta longitudinal en losa"),
                ("transverse", "Grieta transversal en losa"),
                ("diagonal", "Grieta diagonal en losa"),
                ("around_support", "Grietas alrededor de columna o apoyo"),
                ("radial", "Grietas radiales desde un apoyo"),
                ("map_cracking", "Grietas en malla o retícula"),
                ("slab_beam_joint", "Grieta en unión entre losa y viga"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
        _element(
            "other",
            "Otro elemento",
            damages=[
                ("material_detachment", "Desprendimiento de material"),
                ("deformation", "Deformación visible"),
                ("joint_or_support_separation", "Separación en uniones o apoyos"),
                ("displacement", "Desplazamiento visible"),
                ("corrosion", "Corrosión visible"),
                ("rupture_or_partial_collapse", "Rotura o colapso parcial"),
                ("moisture", "Humedad o filtraciones"),
                ("other", "Otro daño"),
            ],
            cracks=[
                ("longitudinal", "Grieta longitudinal"),
                ("transverse", "Grieta transversal"),
                ("diagonal", "Grieta diagonal"),
                ("crossed", "Grietas cruzadas"),
                ("other", "Otra fisura o grieta"),
            ],
        ),
    ),
)

# Published versions. Never edit or remove an entry: add a new version.
CATALOGS = MappingProxyType({_CATALOG_2026_1.version: _CATALOG_2026_1})


def get_catalog(version: str) -> Catalog:
    try:
        return CATALOGS[version]
    except KeyError:
        raise UnknownCatalogVersion(version) from None


def options_for(version: str, element_type: str, category: str | None = None) -> tuple[CatalogOption, ...]:
    """Options of one element type, optionally of one category, in catalog order."""
    element = get_catalog(version).element_type(element_type)
    if element is None:
        return ()
    return tuple(option for option in element.options if category is None or option.category == category)


def validate_element_type(version: str, element_type: str) -> ElementType:
    element = get_catalog(version).element_type(element_type)
    if element is None:
        raise ValidationError("El tipo de elemento no existe en el catálogo de la inspección.", code="invalid_element")
    return element


def validate_finding(version: str, element_type: str, category: str, code: str, detail: str = "") -> CatalogOption:
    """Check that a finding belongs to the element type and category in this catalog version."""
    option = validate_element_type(version, element_type).option(code)
    if option is None or option.category != category:
        raise ValidationError(
            "La opción seleccionada no corresponde a este tipo de elemento.", code="invalid_finding"
        )
    if option.requires_detail and not detail.strip():
        raise ValidationError("Describe el daño o la grieta seleccionada como «otro».", code="detail_required")
    return option


def label_for(version: str, code: str) -> str:
    """Label of a stored finding code, resolved through its recorded catalog version."""
    element_code = code.split(".", 1)[0]
    element = get_catalog(version).element_type(element_code)
    option = element.option(code) if element else None
    if option is None:
        raise LookupError(f"{code!r} is not defined in catalog {version}")
    return option.label
