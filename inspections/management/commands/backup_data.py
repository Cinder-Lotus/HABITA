"""Consistent backup of the database and the evidence files (SPEC-E4, RE4-03 and section 5; E4-TA3).

    manage.py backup_data

Writes a new directory under HABITA_BACKUP_ROOT with ``database.dump``
(pg_dump, custom format), ``evidence/`` (every referenced file, byte to
byte) and ``MANIFEST.json``. While it runs it holds the evidence maintenance
lock in exclusive mode, so no addition or removal can start or commit; the
dump, the evidence list and the table counts all come from one exported
REPEATABLE READ snapshot. Each copied file must match the size and SHA-256
recorded in its row, otherwise the backup fails. The directory is written as
``<name>.partial`` and renamed only when complete.

It never modifies the database or the evidence root. Restoring is manual.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from inspections import backups, evidence_storage
from inspections.backups import BackupError
from inspections.locking import excluding_evidence_writers
from inspections.models import InspectionEvidence


class Command(BaseCommand):
    help = "Copia coherente de la base de datos y de las evidencias privadas, con manifiesto (SPEC-E4, sección 5)."

    def handle(self, *args, **options) -> None:
        try:
            target = self._backup()
        except BackupError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"Copia completa: {target.name} (en HABITA_BACKUP_ROOT). Verifícala con verify_backup.")

    def _backup(self):
        problems = evidence_storage.root_problems()
        if problems:
            raise BackupError(" ".join(problem.message for problem in problems))
        evidence_root = evidence_storage.configured_location()
        root = backups.checked_backup_root(evidence_root)
        backups.tool("pg_dump")
        name = "habita-backup-" + timezone.localtime().strftime("%Y%m%d-%H%M%S")
        target, partial = root / name, root / f"{name}.partial"
        if target.exists() or partial.exists():
            raise BackupError(f"Ya existe una copia llamada {name}.")
        root.mkdir(parents=True, exist_ok=True)
        partial.mkdir()

        with excluding_evidence_writers(), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute("SELECT pg_export_snapshot()")
                snapshot = cursor.fetchone()[0]
            manifest = self._manifest(evidence_root)
            dump = partial / backups.DUMP
            backups.run_tool(
                "pg_dump", "--format", "custom", "--no-owner", "--snapshot", snapshot, "--file", str(dump), backups.database()["name"]
            )
            manifest["dump"] = {"file": backups.DUMP, "size": dump.stat().st_size, "sha256": backups.sha256_of(dump)}
            for entry in manifest["evidence"]:
                self._copy(evidence_root, partial, entry)
        backups.write_manifest(partial, manifest)
        partial.rename(target)
        return target

    def _manifest(self, evidence_root) -> dict:
        rows = InspectionEvidence.objects.order_by("storage_key").values_list("storage_key", "size_bytes", "sha256")
        with connection.cursor() as cursor:
            tables = sorted(connection.introspection.table_names(cursor))
            counts = {}
            for table in tables:
                cursor.execute(f"SELECT count(*) FROM {connection.ops.quote_name(table)}")
                counts[table] = cursor.fetchone()[0]
        return {
            "format": backups.MANIFEST_FORMAT,
            "created_at": timezone.now().isoformat(),
            "environment": evidence_storage.configured_environment(),
            "migrations_applied": MigrationRecorder.Migration.objects.count(),
            "table_counts": counts,
            "evidence": [{"key": key, "size": size, "sha256": sha256} for key, size, sha256 in rows],
        }

    def _copy(self, evidence_root, partial, entry: dict) -> None:
        source = evidence_root / entry["key"]
        if not source.is_file() or source.is_symlink() or source.stat().st_size != entry["size"]:
            raise BackupError(f"La evidencia {entry['key']} falta o no tiene el tamaño registrado: copia no realizada.")
        copied = backups.copy_with_digest(source, partial / backups.EVIDENCE_DIRECTORY / entry["key"])
        if copied != entry["sha256"]:
            raise BackupError(f"La evidencia {entry['key']} no coincide con su SHA-256 registrado: copia no realizada.")
