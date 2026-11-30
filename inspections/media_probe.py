"""Bounded execution of the external ffprobe (SPEC-E3, section 7.2; ADR-0003, decision 4; E3-TA3).

Infrastructure only: it runs the approved ffprobe on an application-controlled
local file and returns its JSON report. The video policy that judges the
report lives in ``inspections.evidence_validation``.

Execution contract:

- the executable is ``settings.HABITA_FFPROBE_PATH``, an absolute path never
  looked up in PATH; nothing in the command comes from the client;
- argument list with ``shell=False``; the only input is ``file:<absolute
  path>`` of the temporary file, never a URL;
- ``-protocol_whitelist file``, the mov/mp4 demuxer forced and alone in
  ``-format_whitelist``, ``-enable_drefs 0`` and ``-use_absolute_path 0``
  (both documented as off by default; kept off explicitly);
- closed stdin, working directory of the input, minimal environment, no
  console window on Windows;
- 10 s wall clock (monotonic) and 64 KiB of stdout / 8 KiB of stderr enforced
  while the process runs: both pipes are drained by reader threads, and the
  process is killed and reaped as soon as a limit is crossed.

Limits. These controls restrict what ffprobe opens and how long it may run;
they are not an operating-system sandbox and do not cap the process memory.
ffprobe inspects the container and the streams; it is not a malware scanner
and does not prove that every frame decodes.
"""

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

# The version the video profile and its fixtures were verified with (I-2: Gyan.dev 9.1 essentials).
EXPECTED_VERSION = (9, 1)
TIMEOUT_SECONDS = 10.0
STDOUT_LIMIT_BYTES = 64 * 1024
STDERR_LIMIT_BYTES = 8 * 1024
READ_CHUNK_BYTES = 4096
READER_JOIN_SECONDS = 5.0

# Only the fields the video profile needs (SPEC-E3, section 7.2).
SHOW_ENTRIES = (
    "format=format_name,duration,size:format_tags=major_brand:"
    "stream=index,codec_type,codec_name,profile,pix_fmt,level,width,height,duration,nb_frames,nb_read_packets:"
    "stream_side_data=rotation"
)


class MediaProbeUnavailable(Exception):
    """ffprobe is not configured or cannot be started: videos cannot be validated."""


class ProbeFailed(Exception):
    """ffprobe ran but its result cannot be trusted (timeout, output limit, exit code, error output, bad JSON)."""


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: bytes
    stderr: bytes


def configured_executable() -> Path:
    configured = settings.HABITA_FFPROBE_PATH
    path = Path(configured) if configured else None
    if path is None or not path.is_absolute() or not path.is_file():
        raise MediaProbeUnavailable("HABITA_FFPROBE_PATH must be the absolute path of the approved ffprobe.")
    return path


def ffprobe_command(executable: Path, path: Path) -> list[str]:
    if not path.is_absolute():
        raise ValueError("ffprobe only inspects absolute paths of application-controlled files.")
    return [
        str(executable),
        "-hide_banner",
        "-v", "error",
        "-protocol_whitelist", "file",
        "-f", "mp4",
        "-format_whitelist", "mov",
        "-enable_drefs", "0",
        "-use_absolute_path", "0",
        "-count_packets",
        "-show_entries", SHOW_ENTRIES,
        "-of", "json",
        f"file:{path}",
    ]  # fmt: skip


def probe(path: Path) -> dict:
    """The ffprobe report of ``path``; raises MediaProbeUnavailable or ProbeFailed."""
    path = Path(path)
    return parse_report(run_bounded(ffprobe_command(configured_executable(), path), cwd=path.parent))


def parse_report(result: ProcessResult) -> dict:
    if result.returncode != 0:
        raise ProbeFailed(f"exit_code {result.returncode}")
    if result.stderr.strip():
        # With -v error, any message is an error the demuxer or a parser met (e.g. truncation).
        raise ProbeFailed("error_output")
    try:
        report = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProbeFailed("invalid_output") from None
    if not isinstance(report, dict) or not isinstance(report.get("streams"), list) or not isinstance(
        report.get("format"), dict
    ):
        raise ProbeFailed("invalid_output")
    return report


def _minimal_environment() -> dict[str, str]:
    # Windows system DLLs need SYSTEMROOT; nothing else (no secrets, no PATH) reaches the child.
    names = ("SYSTEMROOT",) if sys.platform == "win32" else ()
    return {name: os.environ[name] for name in names if name in os.environ}


class _BoundedReader(threading.Thread):
    """Drains one pipe, keeping at most ``limit`` bytes; sets ``exceeded`` past it."""

    def __init__(self, pipe, limit: int, on_exceeded):
        super().__init__(daemon=True)
        self.pipe = pipe
        self.limit = limit
        self.on_exceeded = on_exceeded
        self.data = bytearray()
        self.exceeded = False

    def run(self) -> None:
        try:
            while chunk := self.pipe.read1(READ_CHUNK_BYTES):
                if len(self.data) + len(chunk) > self.limit:
                    self.exceeded = True
                    self.on_exceeded()
                    return
                self.data.extend(chunk)
        except (OSError, ValueError):
            # The pipe was closed because the process was killed; the caller reports why.
            return


def run_bounded(command: list[str], *, cwd: Path, timeout: float = TIMEOUT_SECONDS) -> ProcessResult:
    """Run ``command`` with the execution contract's time and output limits."""
    try:
        process = subprocess.Popen(
            command,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=_minimal_environment(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        raise MediaProbeUnavailable("ffprobe could not be started.") from error

    readers = [
        _BoundedReader(process.stdout, STDOUT_LIMIT_BYTES, process.kill),
        _BoundedReader(process.stderr, STDERR_LIMIT_BYTES, process.kill),
    ]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + timeout
    try:
        process.wait(timeout=max(deadline - time.monotonic(), 0))
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for reader in readers:
            reader.join(READER_JOIN_SECONDS)
        process.stdout.close()
        process.stderr.close()

    stdout_reader, stderr_reader = readers
    if stdout_reader.exceeded:
        raise ProbeFailed("stdout_limit")
    if stderr_reader.exceeded:
        raise ProbeFailed("stderr_limit")
    if timed_out:
        raise ProbeFailed("timeout")
    return ProcessResult(returncode=process.returncode, stdout=bytes(stdout_reader.data), stderr=bytes(stderr_reader.data))
