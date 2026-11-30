"""Explicit initialization of the private evidence root (SPEC-E3, section 6; E3-TA1).

    manage.py init_evidence_root

Creates the configured root (STORAGES["evidence"]) and its environment marker
for HABITA_EVIDENCE_ENVIRONMENT. It accepts no path: it acts only on the
configured root. It refuses unsafe or overlapping paths, never overwrites a
marker, never adopts a directory that already holds other files, and is a
no-op on a root already initialized for the same environment.
"""

from django.core.management.base import BaseCommand, CommandError

from inspections import evidence_storage


class Command(BaseCommand):
    help = "Crea la raíz privada de evidencias configurada y su marcador de entorno. Nunca sobrescribe un marcador."
    # The evidence storage check is an error in production while the root is missing; this
    # command is what fixes it, and it validates the root itself before and after acting.
    requires_system_checks = []

    def handle(self, *args, **options) -> None:
        location = evidence_storage.configured_location()
        environment = evidence_storage.configured_environment()
        try:
            created = evidence_storage.initialize_root(location, environment)
        except evidence_storage.RootInitializationError as error:
            raise CommandError(str(error)) from error

        if created:
            self.stdout.write(f"Raíz de evidencias inicializada para el entorno «{environment}»: {location}")
        else:
            self.stdout.write(f"La raíz de evidencias ya estaba inicializada para el entorno «{environment}»: {location}")
