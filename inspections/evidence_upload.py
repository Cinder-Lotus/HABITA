"""Reception of evidence uploads and request limits (SPEC-E3, section 7.3; E3-TA4).

``evidence_upload`` decorates the views that receive evidence. For those views
only, Django's default upload handlers are replaced by ``EvidenceUploadHandler``,
which writes every file to a temporary file owned by the application (in
``FILE_UPLOAD_TEMP_DIR``), computing its SHA-256 and counting the bytes
actually received. The rest of the site keeps Django's defaults.

Whole-request limits (no file of a rejected request is offered to the view):

- more than ``DATA_UPLOAD_MAX_NUMBER_FILES`` (10) files: Django stops parsing;
- a declared ``Content-Length`` above 105,906,176 bytes (100 MiB of files plus
  1 MiB for headers and fields): reception stops at the first file, before
  anything is written;
- a file above 52,428,800 bytes, or more than 104,857,600 bytes of file content
  in the request, counted on the bytes received (never on client-supplied
  sizes): reception stops there.

After a stop, Django discards the rest of the body without storing it, so the
fields sent before the files (the CSRF token of a plain form comes first) are
still read. Persistent quotas (files per element, bytes per inspection) belong
to the domain services under the inspection lock (E3-TA7), not here.

CSRF. Upload handlers can only be replaced before the body is read, and the
CSRF check reads it; ``evidence_upload`` therefore follows Django's documented
pattern: the outer view is ``csrf_exempt``, installs the handler and parses the
body, and the decorated view is wrapped in ``csrf_protect``, so the token is
always checked. Limitation: when Django refuses the file count it discards every
field, so a plain form (without HTMX's header token) gets the generic CSRF
refusal instead of the message (SPEC-E3, section 7.3; R19).

Temporary files never outlive the request: they are removed when the view
returns or raises, and when the upload is rejected or interrupted.

Limits. Bytes still cross the network before a stop; the web server's body
limit (E4) protects that stretch. Concurrent requests may each hold up to
100 MiB of temporary files; there is no global disk budget here.
"""

import hashlib
import logging
import os
import tempfile
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.core.exceptions import RequestDataTooBig, TooManyFilesSent
from django.core.files.uploadedfile import UploadedFile
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.http import UnreadablePostError
from django.views.decorators.csrf import csrf_exempt, csrf_protect

from inspections.evidence_validation import VIDEO_MAX_BYTES

logger = logging.getLogger(__name__)

# Provisional academic limits (SPEC-E3, section 7.3).
FILE_RECEIVE_MAX_BYTES = VIDEO_MAX_BYTES  # the largest file of any approved kind: 50 MiB
AGGREGATE_MAX_BYTES = 100 * 1024 * 1024  # 104,857,600 bytes of file content per request
MULTIPART_OVERHEAD_BYTES = 1024 * 1024  # headers and fields around the files
REQUEST_BODY_MAX_BYTES = AGGREGATE_MAX_BYTES + MULTIPART_OVERHEAD_BYTES  # 105,906,176
TEMPORARY_PREFIX = "habita-evidence-upload-"

REJECTION_MESSAGES = {
    "too_many_files": "Puedes enviar como máximo 10 archivos a la vez; no se guardó ninguno.",
    "file_too_large": "Un archivo supera el tamaño máximo de 50 MiB; no se guardó ninguno.",
    "aggregate_too_large": "Los archivos superan en conjunto el máximo de 100 MiB por envío; no se guardó ninguno.",
    "request_too_large": "El envío supera el máximo de 100 MiB; no se guardó ningún archivo.",
    "interrupted": "El envío se interrumpió antes de terminar; no se guardó ningún archivo.",
}


@dataclass
class ReceivedFile:
    """A file of the request, already on disk. Name and type come from the client: never trusted."""

    field_name: str
    original_name: str
    declared_content_type: str
    temporary_path: Path
    size: int = 0
    sha256: str = ""


@dataclass(frozen=True)
class UploadOutcome:
    rejection: str | None = None
    files: list[ReceivedFile] = field(default_factory=list)

    @property
    def message(self) -> str:
        return REJECTION_MESSAGES.get(self.rejection, "")


class _ReceivedUploadedFile(UploadedFile):
    """What Django puts in ``request.FILES``: the application's temporary file, opened read-only."""

    def __init__(self, received: ReceivedFile):
        super().__init__(
            file=received.temporary_path.open("rb"),
            name=received.original_name,
            content_type=received.declared_content_type,
            size=received.size,
        )
        self.received = received

    def temporary_file_path(self) -> str:
        return str(self.received.temporary_path)


class EvidenceUploadHandler(FileUploadHandler):
    def __init__(self, request=None):
        super().__init__(request)
        self.rejection: str | None = None
        self.received: list[ReceivedFile] = []
        self._aggregate = 0
        self._uploaded: list[_ReceivedUploadedFile] = []
        self._current: ReceivedFile | None = None
        self._handle = None
        self._hash = None

    def handle_raw_input(self, input_data, META, content_length, boundary, encoding=None):
        if content_length > REQUEST_BODY_MAX_BYTES:
            self.rejection = "request_too_large"

    def new_file(self, field_name, file_name, content_type, content_length, charset=None, content_type_extra=None):
        if self.rejection:
            raise StopUpload(connection_reset=False)
        descriptor, temporary = tempfile.mkstemp(prefix=TEMPORARY_PREFIX, dir=settings.FILE_UPLOAD_TEMP_DIR)
        self._handle = os.fdopen(descriptor, "wb")
        self._hash = hashlib.sha256()
        # Django's parser already reduced the name to a base name of at most 255 characters.
        self._current = ReceivedFile(field_name, file_name, content_type or "", Path(temporary))
        self.received.append(self._current)

    def receive_data_chunk(self, raw_data, start):
        self._current.size += len(raw_data)
        self._aggregate += len(raw_data)
        if self._current.size > FILE_RECEIVE_MAX_BYTES:
            self._stop("file_too_large")
        if self._aggregate > AGGREGATE_MAX_BYTES:
            self._stop("aggregate_too_large")
        self._handle.write(raw_data)
        self._hash.update(raw_data)

    def file_complete(self, file_size):
        self._close_current()
        self._current.sha256 = self._hash.hexdigest()
        uploaded = _ReceivedUploadedFile(self._current)
        self._uploaded.append(uploaded)
        return uploaded

    def upload_interrupted(self):
        self.rejection = self.rejection or "interrupted"
        self._close_current()

    def reject(self, code: str) -> None:
        self.rejection = self.rejection or code
        self._close_current()

    def outcome(self) -> UploadOutcome:
        if self.rejection:
            return UploadOutcome(rejection=self.rejection)
        return UploadOutcome(files=list(self.received))

    def cleanup(self) -> None:
        self._close_current()
        for uploaded in self._uploaded:
            uploaded.close()  # Windows cannot remove an open file
        for received in self.received:
            try:
                received.temporary_path.unlink(missing_ok=True)
            except OSError:
                # Leaving a temporary file is not worth failing the response; it is logged without names.
                logger.warning("An evidence upload temporary file could not be removed.")

    def _stop(self, code: str) -> None:
        self.rejection = code
        self._close_current()
        raise StopUpload(connection_reset=False)

    def _close_current(self) -> None:
        if self._handle is not None and not self._handle.closed:
            self._handle.close()


def evidence_upload(view):
    """Receive the request's files with ``EvidenceUploadHandler``, then run ``view`` under CSRF protection."""
    protected_view = csrf_protect(view)

    # csrf_exempt is safe here: the CSRF check is not skipped but deferred until the body has
    # been parsed with the evidence handler (Django's documented pattern for per-view handlers).
    @csrf_exempt
    @wraps(view)
    def receive_then_protect(request, *args, **kwargs):
        handler = EvidenceUploadHandler(request)
        request.upload_handlers = [handler]
        try:
            try:
                request.POST  # noqa: B018 - parse now, with the evidence handler
            except (TooManyFilesSent, RequestDataTooBig) as error:
                handler.reject("too_many_files" if isinstance(error, TooManyFilesSent) else "request_too_large")
            except UnreadablePostError:
                handler.reject("interrupted")
            request.evidence_upload = handler.outcome()
            return protected_view(request, *args, **kwargs)
        finally:
            handler.cleanup()

    return receive_then_protect


def received_upload(request) -> UploadOutcome:
    """What ``evidence_upload`` received for this request."""
    return request.evidence_upload
