"""Non-destructive verification of a backup (SPEC-E4, RE4-04 and section 5; E4-TA3).

    manage.py verify_backup <backup directory>

1. The manifest is readable; the dump and every evidence file match its sizes
   and SHA-256; no unexpected file is present.
2. ``pg_restore --list`` reads the dump.
3. The dump is restored into a new temporary database (never the configured
   one), whose table counts, migrations and evidence rows must equal the
   manifest.
4. The evidence files are restored into a new temporary directory, and every
   restored row must find its file there with its recorded SHA-256.

The temporary database and directory are always removed. Nothing touches the
configured database or the evidence root.
"""

import secrets
import tempfile
import time
from pathlib import Path

import psycopg
from psycopg import sql

from django.core.management.base import BaseCommand, CommandError

from inspections import backups, evidence_storage
from inspections.backups import BackupError

TEMPORARY_DATABASE_PREFIX = "habita_verify_"
DROP_ATTEMPTS = 10
DROP_RETRY_SECONDS = 0.5


class Command(BaseCommand):
    help = "Verifica una copia sin tocar la base ni la raíz reales: sumas, restauración aislada y coherencia (SPEC-E4, sección 5)."

    def add_arguments(self, parser):
        parser.add_argument("directory", help="Directorio de la copia (por ejemplo, dentro de HABITA_BACKUP_ROOT).")

    def handle(self, *args, **options) -> None:
        try:
            summary = self._verify(Path(options["directory"]))
        except BackupError as error:
            raise CommandError(f"Copia no válida: {error}") from error
        self.stdout.write(summary)

    def _verify(self, directory: Path) -> str:
        manifest = backups.read_manifest(directory)
        self._check_keys(manifest)
        self._check_files(directory, manifest)
        backups.run_tool("pg_restore", "--list", str(directory / backups.DUMP))

        db = backups.database()
        name = TEMPORARY_DATABASE_PREFIX + secrets.token_hex(6)
        if name == db["name"]:
            raise BackupError("El nombre temporal coincide con la base configurada.")
        self._execute(db, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        restored_files = Path(tempfile.mkdtemp(prefix="habita-verify-evidence-"))
        try:
            backups.run_tool("pg_restore", "--no-owner", "--exit-on-error", "--dbname", name, str(directory / backups.DUMP), db=db)
            rows = self._compare_database(db, name, manifest)
            self._restore_files(directory, restored_files, rows)
        finally:
            self._drop(db, name)
            backups.remove_tree(restored_files)
        return (
            f"Copia válida: volcado y {len(rows)} evidencias con sus SHA-256, restauración aislada con "
            f"{manifest['migrations_applied']} migraciones y los recuentos del manifiesto; base y directorio temporales eliminados."
        )

    def _check_keys(self, manifest: dict) -> None:
        """Every manifest key must be a storage key (no traversal, absolute or foreign paths), before any file is read."""
        entries = manifest.get("evidence")
        if not isinstance(entries, list):
            raise BackupError("la lista de evidencias del manifiesto no es válida.")
        for entry in entries:
            key = entry.get("key") if isinstance(entry, dict) else None
            try:
                evidence_storage.validate_storage_key(key)
            except evidence_storage.InvalidStorageKey:
                raise BackupError("el manifiesto contiene una clave de evidencia no válida.") from None

    def _check_files(self, directory: Path, manifest: dict) -> None:
        for path in (directory, directory / backups.DUMP, directory / backups.EVIDENCE_DIRECTORY):
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise BackupError("la copia contiene enlaces; no se siguen.")
        dump = directory / backups.DUMP
        if not dump.is_file() or backups.sha256_of(dump) != manifest["dump"]["sha256"]:
            raise BackupError("el volcado falta o no coincide con su SHA-256.")
        evidence = directory / backups.EVIDENCE_DIRECTORY
        expected = {entry["key"]: entry for entry in manifest["evidence"]}
        present = set()
        for path in evidence.rglob("*") if evidence.exists() else ():
            if path.is_symlink() or path.is_junction():
                raise BackupError("la copia contiene enlaces; no se siguen.")
            if path.is_file():
                present.add(path.relative_to(evidence).as_posix())
        evidence_root = evidence.resolve() if evidence.exists() else evidence
        if present - expected.keys():
            raise BackupError("hay archivos que el manifiesto no declara.")
        for key, entry in expected.items():
            path = evidence / key
            if evidence.exists() and evidence_root not in path.resolve().parents:
                raise BackupError("una evidencia queda fuera del directorio de la copia.")
            if not path.is_file() or path.stat().st_size != entry["size"] or backups.sha256_of(path) != entry["sha256"]:
                raise BackupError(f"la evidencia {key} falta o no coincide con su SHA-256.")

    def _compare_database(self, db: dict, name: str, manifest: dict) -> list[tuple]:
        with self._connect(db, name) as restored, restored.cursor() as cursor:
            for table, expected in manifest["table_counts"].items():
                cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
                if cursor.fetchone()[0] != expected:
                    raise BackupError(f"la tabla {table} restaurada no tiene los registros del manifiesto.")
            cursor.execute("SELECT count(*) FROM django_migrations")
            if cursor.fetchone()[0] != manifest["migrations_applied"]:
                raise BackupError("las migraciones restauradas no coinciden con el manifiesto.")
            cursor.execute("SELECT storage_key, size_bytes, sha256 FROM inspections_inspectionevidence ORDER BY storage_key")
            rows = cursor.fetchall()
        if [{"key": key, "size": size, "sha256": sha256} for key, size, sha256 in rows] != manifest["evidence"]:
            raise BackupError("las evidencias restauradas no coinciden con el manifiesto.")
        return rows

    def _restore_files(self, directory: Path, restored: Path, rows: list[tuple]) -> None:
        source = directory / backups.EVIDENCE_DIRECTORY
        for key, size, sha256 in rows:
            copied = backups.copy_with_digest(source / key, restored / key)
            if copied != sha256 or (restored / key).stat().st_size != size:
                raise BackupError(f"la evidencia restaurada {key} no coincide con su fila.")

    def _drop(self, db: dict, name: str) -> None:
        """Drop the temporary database. Without FORCE: it would try to terminate other roles' backends
        (an autovacuum worker on the freshly restored database) and fail for lack of privilege. A plain DROP
        makes PostgreSQL stop autovacuum workers itself; a brief retry covers sessions still closing."""
        statement = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
        for attempt in range(DROP_ATTEMPTS):
            try:
                self._execute(db, statement)
                return
            except psycopg.errors.ObjectInUse:
                if attempt == DROP_ATTEMPTS - 1:
                    raise BackupError(f"no se pudo borrar la base temporal {name}; bórrala a mano.") from None
                time.sleep(DROP_RETRY_SECONDS)

    def _connect(self, db: dict, name: str):
        return psycopg.connect(dbname=name, user=db["user"], password=db["password"], host=db["host"], port=db["port"])

    def _execute(self, db: dict, statement) -> None:
        with psycopg.connect(
            dbname=db["name"], user=db["user"], password=db["password"], host=db["host"], port=db["port"], autocommit=True
        ) as maintenance:
            maintenance.execute(statement)
