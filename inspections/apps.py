from django.apps import AppConfig


class InspectionsConfig(AppConfig):
    """Inspections, evaluated elements, findings, insurance, catalog and domain services (ADR-0002).

    May depend on accounts, audit and properties; none of them depends on it.
    """

    name = "inspections"
    verbose_name = "Inspecciones"

    def ready(self) -> None:
        from inspections import checks  # noqa: F401  (registers the evidence storage check)
