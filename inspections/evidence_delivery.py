"""Authorized private evidence delivery (SPEC-E3, section 12; ADR-0003, decision 5; E3-TA8).

Evidence files are served only by these views, never by URL of the storage,
MEDIA or the web server. Each request authorizes itself again: the evidence
is looked up inside an inspection the user may read (``consultable_inspections``:
their own, also after losing the technical authorization; the administrative
consultant is added in E3-TA15). Anything else answers the generic 404, before
the file size, name or type is disclosed.

- **Preview** (``inline``): GET and HEAD, one byte range at most (RFC 9110):
  a satisfiable single range is 206, a start at or past the end is 416 with
  ``bytes */size``, and several ranges, invalid syntax or an ``If-Range``
  header are ignored (200, whole file). HEAD answers the headers only and
  ignores ranges. Automatic requests (images, video metadata, ranges) never
  extend the session (``no_session_activity``).
- **Download** (``attachment``): GET only, never ranges. It counts as user
  activity, and ``evidence_downloaded`` is recorded before any byte is sent;
  if the event cannot be recorded, nothing is sent (fail closed). The event
  means an authorized download started, not that it was received.

A file that is missing, unreadable or of another size than recorded answers
404 and is logged without personal data; nothing is repaired here (that is
``manage.py reconcile_evidence``, read-only). Files are streamed in bounded
chunks and closed when the response is closed, consumed or not. Bytes already
sent cannot be recalled: a revocation affects the following requests.
"""

import os
import logging
import re

from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils.cache import add_never_cache_headers
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_GET, require_http_methods

from accounts.session_policy import no_session_activity
from audit.models import AuditAction
from audit.services import record_event
from inspections import evidence_storage
from inspections.access import consultable_inspections
from inspections.audit_metadata import evidence_metadata
from inspections.evidence_services import display_name
from inspections.models import InspectionEvidence

logger = logging.getLogger(__name__)

FULL, PARTIAL, UNSATISFIABLE = "full", "partial", "unsatisfiable"
STREAM_CHUNK_BYTES = 64 * 1024
# One range, decimal positions of at most 19 digits (a signed 64-bit integer); anything else is ignored.
SINGLE_RANGE = re.compile(r"bytes=(\d{0,19})-(\d{0,19})")
FILE_CONTENT_SECURITY_POLICY = "default-src 'none'; sandbox"


def parse_range(header: str | None, size: int) -> tuple[str, tuple[int, int] | None]:
    """Decide how to answer a Range header for a file of ``size`` bytes (size > 0).

    Returns (FULL, None), (PARTIAL, (first, last)) with inclusive positions,
    or (UNSATISFIABLE, None).
    """
    match = SINGLE_RANGE.fullmatch(header or "")
    if match is None:
        return FULL, None
    first, last = match.groups()
    if not first and not last:
        return FULL, None
    if not first:  # suffix: the last N bytes
        length = int(last)
        return (UNSATISFIABLE, None) if length == 0 else (PARTIAL, (max(size - length, 0), size - 1))
    start = int(first)
    if last and int(last) < start:  # an explicit end before the start is invalid syntax
        return FULL, None
    if start >= size:
        return UNSATISFIABLE, None
    return PARTIAL, (start, min(int(last), size - 1) if last else size - 1)


class _FileSlice:
    """Streams ``length`` bytes from ``start`` of an open file in bounded chunks; closes it on close()."""

    def __init__(self, handle, start: int, length: int):
        self.handle = handle
        self.handle.seek(start)
        self.remaining = length

    def __iter__(self):
        while self.remaining > 0:
            chunk = self.handle.read(min(STREAM_CHUNK_BYTES, self.remaining))
            if not chunk:  # the file shrank while streaming: stop rather than pad
                return
            self.remaining -= len(chunk)
            yield chunk

    def close(self) -> None:
        self.handle.close()


def _readable_evidence(request, inspection_id: int, evidence_id: int) -> InspectionEvidence:
    """The evidence, only inside an inspection the user may read; anything else is a generic 404."""
    inspection = get_object_or_404(consultable_inspections(request.user), pk=inspection_id)
    return get_object_or_404(
        InspectionEvidence.objects.select_related("element"), pk=evidence_id, element__inspection=inspection
    )


def _available_size(evidence: InspectionEvidence) -> int | None:
    """The recorded size if the stored file exists with it; otherwise None (logged, never repaired)."""
    size = evidence_storage.stored_size(evidence.storage_key)
    if size != evidence.size_bytes:
        logger.warning("Evidence %s is unavailable: stored file missing or of another size.", evidence.pk)
        return None
    return size


def _open(evidence: InspectionEvidence):
    """Open the stored file and check the size of what was opened.

    A file that vanished or changed since the size check is a generic 404 too:
    the announced length always matches the opened file at opening time.
    """
    try:
        handle = evidence_storage.open_for_reading(evidence.storage_key)
    except (FileNotFoundError, evidence_storage.EvidenceStorageError) as error:
        logger.warning("Evidence %s disappeared before it could be opened.", evidence.pk)
        raise Http404 from error
    if os.fstat(handle.fileno()).st_size != evidence.size_bytes:
        handle.close()
        logger.warning("Evidence %s changed before it could be opened.", evidence.pk)
        raise Http404
    return handle


def _secure(response: HttpResponse, evidence: InspectionEvidence, *, as_attachment: bool) -> HttpResponse:
    response["Content-Type"] = evidence.content_type
    response["Content-Disposition"] = content_disposition_header(as_attachment, display_name(evidence.original_name))
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = FILE_CONTENT_SECURITY_POLICY
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    add_never_cache_headers(response)
    return response


@require_http_methods(["GET", "HEAD"])
@no_session_activity
def preview(request, inspection_id: int, evidence_id: int):
    evidence = _readable_evidence(request, inspection_id, evidence_id)
    size = _available_size(evidence)
    if size is None:
        raise Http404

    if request.method == "HEAD":
        response = HttpResponse()
        response["Content-Length"] = str(size)
    else:
        range_header = None if "If-Range" in request.headers else request.headers.get("Range")
        decision, interval = parse_range(range_header, size)
        if decision == UNSATISFIABLE:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            return _secure(response, evidence, as_attachment=False)
        start, end = interval if decision == PARTIAL else (0, size - 1)
        handle = _open(evidence)
        response = StreamingHttpResponse(
            _FileSlice(handle, start, end - start + 1), status=206 if decision == PARTIAL else 200
        )
        response["Content-Length"] = str(end - start + 1)
        if decision == PARTIAL:
            response["Content-Range"] = f"bytes {start}-{end}/{size}"
    response["Accept-Ranges"] = "bytes"
    return _secure(response, evidence, as_attachment=False)


@require_GET
def download(request, inspection_id: int, evidence_id: int):
    evidence = _readable_evidence(request, inspection_id, evidence_id)
    size = _available_size(evidence)
    if size is None:
        raise Http404
    handle = _open(evidence)
    try:
        record_event(
            AuditAction.EVIDENCE_DOWNLOADED,
            actor=request.user,
            target=evidence.element.inspection,
            request=request,
            metadata=evidence_metadata(evidence),
        )
    except Exception:
        handle.close()  # fail closed: no event, no bytes
        raise
    response = StreamingHttpResponse(_FileSlice(handle, 0, size))
    response["Content-Length"] = str(size)
    return _secure(response, evidence, as_attachment=True)
