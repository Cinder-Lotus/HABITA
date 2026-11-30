"""Read-only diagnosis of evidence rows against evidence files (SPEC-E3, section 10.5; E3-TA9).

    manage.py reconcile_evidence

Compares the InspectionEvidence rows with the configured private root and
reports five classes:

- referenced: a row and its file, with the recorded size;
- missing: a row whose file is absent, or present with another size;
- potential orphan: a file with a valid key and no row;
- unexpected: any other entry (outside the key pattern, foreign directories,
  links, which are never followed, or special files);
- unclassifiable: an entry that could not be listed or inspected.

It never creates, changes or deletes rows or files, and it has no
destructive option. The rows are read once and the files afterwards, with no
lock: the result is not a consistent snapshot. A file written by an upload
that has not committed yet, by an uncertain commit, a failed compensation or
a removal whose deletion failed is reported as a potential orphan, so a
potential orphan is not safe to delete on that basis alone; a controlled
cleanup procedure with real exclusion of writers is deferred to E4.

Exit status (decision D2, 2026-11-29): it reports whether the diagnosis ran,
not whether storage is consistent. 0 when the diagnosis completes, whatever it
finds, including individual unclassifiable entries (the report then says
"Diagnóstico parcial" and how many rows could not be checked; otherwise
"Diagnóstico completo"). Nonzero, with no report, when the root is refused,
when the root itself cannot be listed, or when the rows cannot be read: the
report is written only after the whole diagnosis has run.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from django.core.management.base import BaseCommand, CommandError

from inspections import evidence_storage
from inspections.evidence_storage import STORAGE_KEY_PATTERN
from inspections.models import InspectionEvidence

# The directories new_storage_key creates: evidence/, evidence/<year>/ and evidence/<year>/<month>/.
STRUCTURE_DIRECTORY = re.compile(r"evidence(/[0-9]{4}(/[0-9]{2})?)?")
ROW_CHUNK_SIZE = 2000

CLASS_LABELS = {
    "referenced": "Referenciados",
    "missing": "Ausentes",
    "orphan": "Posibles huérfanos",
    "unexpected": "Entradas inesperadas",
    "unclassifiable": "Sin clasificar",
}
KIND_LABELS = {"directory": "directorio", "link": "enlace (no se sigue)", "file": "archivo fuera del patrón", "other": "entrada especial"}


@dataclass
class Diagnosis:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(CLASS_LABELS, 0))
    details: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    orphan_bytes: int = 0
    unchecked_rows: int = 0

    def add(self, kind: str, detail: str | None = None) -> None:
        self.counts[kind] += 1
        if detail is not None:
            self.details[kind].append(detail)


class Command(BaseCommand):
    help = "Diagnostica, sin modificar nada, la coherencia entre las filas de evidencias y sus archivos privados."

    def handle(self, *args, **options) -> None:
        problems = evidence_storage.root_problems()
        if problems:
            raise CommandError(" ".join(problem.message for problem in problems))

        try:
            diagnosis = _diagnose()
        except evidence_storage.EvidenceStorageError as error:
            raise CommandError(f"Diagnóstico no realizado: {error}") from error
        self._report(diagnosis)

    def _report(self, diagnosis: Diagnosis) -> None:
        self.stdout.write(f"Raíz de evidencias del entorno «{evidence_storage.configured_environment()}».")
        for kind, label in CLASS_LABELS.items():
            self.stdout.write(f"{label}: {diagnosis.counts[kind]}")
        for kind in ("missing", "orphan", "unexpected", "unclassifiable"):
            if diagnosis.details[kind]:
                self.stdout.write(f"\n{CLASS_LABELS[kind]}:")
                for detail in diagnosis.details[kind]:
                    self.stdout.write(f"  {detail}")
        if diagnosis.counts["orphan"]:
            self.stdout.write(f"\nTamaño total de los posibles huérfanos: {diagnosis.orphan_bytes} bytes.")
        if diagnosis.counts["unclassifiable"]:
            self.stdout.write(
                f"\nDiagnóstico parcial: {diagnosis.counts['unclassifiable']} entradas no se pudieron leer y "
                f"{diagnosis.unchecked_rows} filas no se pudieron comprobar."
            )
        else:
            self.stdout.write("\nDiagnóstico completo.")
        self.stdout.write(
            "\nDiagnóstico de solo lectura: no se creó, modificó ni borró nada. Los posibles huérfanos no son seguros "
            "de borrar por este informe: pueden pertenecer a operaciones en curso o con resultado incierto."
        )


def _diagnose() -> Diagnosis:
    recorded = dict(
        InspectionEvidence.objects.values_list("storage_key", "size_bytes").iterator(chunk_size=ROW_CHUNK_SIZE)
    )
    diagnosis = Diagnosis()
    checked: set[str] = set()
    unreadable_directories: list[str] = []

    for entry in evidence_storage.walk_entries():
        if entry.kind == "unreadable":
            diagnosis.add("unclassifiable", f"{entry.path} (no se pudo leer)")
            checked.add(entry.path)
            unreadable_directories.append(entry.path + "/")
        elif entry.kind == "directory" and _is_structure_directory(entry.path):
            continue
        elif entry.kind == "file" and STORAGE_KEY_PATTERN.fullmatch(entry.path):
            checked.add(entry.path)
            _classify_key_file(diagnosis, entry, recorded)
        else:
            diagnosis.add("unexpected", f"{entry.path} ({KIND_LABELS[entry.kind]})")

    for key, size in recorded.items():
        if key in checked:
            continue
        if key.startswith(tuple(unreadable_directories)):
            diagnosis.unchecked_rows += 1  # inside a directory that could not be listed
            continue
        diagnosis.add("missing", f"{key} (sin archivo; registrado con {size} bytes)")
    return diagnosis


def _classify_key_file(diagnosis: Diagnosis, entry: evidence_storage.StoredEntry, recorded: dict[str, int]) -> None:
    if entry.path not in recorded:
        diagnosis.add("orphan", f"{entry.path} ({entry.size} bytes)")
        diagnosis.orphan_bytes += entry.size
    elif entry.size == recorded[entry.path]:
        diagnosis.add("referenced")
    else:
        diagnosis.add("missing", f"{entry.path} (tamaño distinto: registrado {recorded[entry.path]}, encontrado {entry.size} bytes)")


def _is_structure_directory(path: str) -> bool:
    return STRUCTURE_DIRECTORY.fullmatch(path) is not None
