"""Backups of the database and the private evidence files (SPEC-E4, section 5; E4-TA3).

Shared by ``manage.py backup_data`` and ``manage.py verify_backup``. The
PostgreSQL client tools come from HABITA_PG_BIN_DIR (absolute; PATH is never
used) and run with an argument list, no shell, and the password only in the
child's environment. A backup is consistent: it excludes every evidence
writer (``inspections.locking``) and reads the evidence list and the counts
from the same exported snapshot that ``pg_dump`` dumps.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

from django.conf import settings
from django.db import connection

MANIFEST = "MANIFEST.json"
DUMP = "database.dump"
EVIDENCE_DIRECTORY = "evidence"
MANIFEST_FORMAT = 1
CHUNK_BYTES = 1024 * 1024
TOOL_TIMEOUT_SECONDS = 600


class BackupError(Exception):
    """A refusal or a failure, with a message that never contains secrets."""


def tool(name: str) -> Path:
    directory = settings.PG_BIN_DIR
    if not directory or not Path(directory).is_absolute():
        raise BackupError("Define HABITA_PG_BIN_DIR con la ruta absoluta de las herramientas de PostgreSQL.")
    path = Path(directory) / (f"{name}.exe" if os.name == "nt" else name)
    if not path.is_file():
        raise BackupError(f"No se encontró {path.name} en HABITA_PG_BIN_DIR.")
    return path


def database() -> dict:
    """The connection parameters in use (the test database while testing)."""
    values = connection.settings_dict
    return {
        "name": values["NAME"],
        "user": values["USER"],
        "password": values["PASSWORD"],
        "host": values["HOST"] or "localhost",
        "port": str(values["PORT"] or 5432),
    }


def run_tool(name: str, *arguments: str, db: dict | None = None) -> subprocess.CompletedProcess:
    db = db or database()
    command = [str(tool(name)), "--host", db["host"], "--port", db["port"], "--username", db["user"], *arguments]
    environment = {**os.environ, "PGPASSWORD": db["password"]}
    try:
        result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=TOOL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise BackupError(f"{name} no terminó a tiempo.") from None
    if result.returncode != 0:
        raise BackupError(f"{name} falló: {result.stderr.strip()[-500:]}")
    return result


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def copy_with_digest(source: Path, target: Path) -> str:
    """Copy byte to byte and return the SHA-256 of the bytes actually copied."""
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as reading, target.open("xb") as writing:
        while chunk := reading.read(CHUNK_BYTES):
            digest.update(chunk)
            writing.write(chunk)
    return digest.hexdigest()


def is_within(path: Path, parent: Path) -> bool:
    path, parent = path.resolve(), parent.resolve()
    return path == parent or parent in path.parents


def checked_backup_root(evidence_root: Path) -> Path:
    """HABITA_BACKUP_ROOT: absolute, outside the repository and the evidence root (both directions)."""
    if not settings.BACKUP_ROOT or not Path(settings.BACKUP_ROOT).is_absolute():
        raise BackupError("Define HABITA_BACKUP_ROOT con una ruta absoluta fuera del repositorio.")
    root = Path(settings.BACKUP_ROOT)
    repository = Path(settings.BASE_DIR)
    if is_within(root, repository) or is_within(repository, root):
        raise BackupError("HABITA_BACKUP_ROOT no puede estar dentro del repositorio ni contenerlo.")
    if is_within(root, evidence_root) or is_within(evidence_root, root):
        raise BackupError("HABITA_BACKUP_ROOT no puede estar dentro de la raíz de evidencias ni contenerla.")
    return root


def write_manifest(directory: Path, manifest: dict) -> None:
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


def read_manifest(directory: Path) -> dict:
    try:
        manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BackupError("La copia no tiene un MANIFEST.json legible.") from error
    if manifest.get("format") != MANIFEST_FORMAT:
        raise BackupError("El formato del manifiesto no es el esperado.")
    return manifest


def remove_tree(path: Path) -> None:
    """Remove a temporary directory this module created itself."""
    shutil.rmtree(path, ignore_errors=False)
