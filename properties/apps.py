from django.apps import AppConfig


class PropertiesConfig(AppConfig):
    """Housing identity and housing data (ADR-0002). Never depends on inspections."""

    name = "properties"
    verbose_name = "Viviendas"
