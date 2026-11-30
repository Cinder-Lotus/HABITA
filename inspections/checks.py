"""System checks of the evidence infrastructure (SPEC-E3, sections 6 and 7.2; E3-TA1, E3-TA3).

Fail closed: every problem is an error in production, so the deployment
checks refuse an unusable root or a missing ffprobe, and a warning elsewhere,
so a development machine can start before ``manage.py init_evidence_root``
has been run or ffprobe installed. An unexpected ffprobe version is always a
warning: the documented version is the one the video profile was verified with.
"""

import re

from django.conf import settings
from django.core import checks
from django.core.files.storage import InvalidStorageError

from inspections import evidence_storage, media_probe

CHECK_NUMBERS = {
    "relative": "001",
    "alias": "002",
    "overlap": "003",
    "broad": "004",
    "other_environment": "005",
    "missing": "006",
    "not_directory": "007",
    "marker": "008",
    "foreign_marker": "009",
    "not_writable": "010",
    "environment": "011",
    "storage_alias": "012",
}

FFPROBE_VERSION_PATTERN = re.compile(rb"ffprobe version (\d+)\.(\d+)\b")


def _severity() -> tuple[type[checks.CheckMessage], str]:
    if settings.HABITA_EVIDENCE_ENVIRONMENT == "production":
        return checks.Error, "E"
    return checks.Warning, "W"


@checks.register()
def check_evidence_storage(app_configs, **kwargs) -> list[checks.CheckMessage]:
    message_class, prefix = _severity()

    try:
        storage = evidence_storage.evidence_storage()
    except InvalidStorageError:
        storage = None
    if type(storage) is not evidence_storage.PrivateEvidenceStorage:
        problems = [
            evidence_storage.RootProblem(
                "storage_alias", 'STORAGES["evidence"] debe usar inspections.evidence_storage.PrivateEvidenceStorage.'
            )
        ]
    else:
        problems = evidence_storage.root_problems()

    return [
        message_class(problem.message, id=f"inspections.{prefix}{CHECK_NUMBERS[problem.code]}") for problem in problems
    ]


@checks.register()
def check_ffprobe(app_configs, **kwargs) -> list[checks.CheckMessage]:
    message_class, prefix = _severity()
    try:
        executable = media_probe.configured_executable()
    except media_probe.MediaProbeUnavailable:
        return [
            message_class(
                "HABITA_FFPROBE_PATH no apunta a un ffprobe absoluto y existente: los videos no se pueden validar.",
                id=f"inspections.{prefix}101",
            )
        ]
    try:
        result = media_probe.run_bounded([str(executable), "-hide_banner", "-version"], cwd=executable.parent)
    except (media_probe.MediaProbeUnavailable, media_probe.ProbeFailed):
        result = None
    if result is None or result.returncode != 0:
        return [message_class("El ffprobe configurado no se pudo ejecutar.", id=f"inspections.{prefix}102")]

    match = FFPROBE_VERSION_PATTERN.search(result.stdout)
    if match is None or (int(match[1]), int(match[2])) != media_probe.EXPECTED_VERSION:
        expected = ".".join(map(str, media_probe.EXPECTED_VERSION))
        return [
            checks.Warning(
                f"La versión de ffprobe no es la documentada ({expected}); revisa el perfil de video antes de usarla.",
                id="inspections.W103",
            )
        ]
    return []
