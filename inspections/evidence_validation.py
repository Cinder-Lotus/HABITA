"""Validation of evidence content (SPEC-E3, sections 7.1 and 7.2; E3-TA2, E3-TA3).

``validate_image`` and ``validate_video`` work on an application-controlled
temporary file (SPEC-E3, section 7): they open it read-only and close it
before returning, so they never touch a caller-owned stream, and they never
modify it. The SHA-256 is computed by the layer that copies the upload into
that file, not here.

Images (Pillow), order of the checks:

1. size, from the filesystem, before any parsing (Pillow's guidance: enforce a
   size limit before passing data to it);
2. signature: JPEG, PNG or WebP only; the name and the declared type are never
   consulted;
3. ``Image.open`` restricted to the format of that signature (defence in depth,
   as Pillow's security guidance recommends: the signature already routes the
   file, so no other loaded plugin can claim it today), then the exact
   format (Pillow opens a multi-picture MPO even when only JPEG is allowed),
   a single frame, and the declared dimensions and pixel count, all before
   decoding;
4. ``verify()`` (structure and checksums where the format has them) and, on a
   fresh open because ``verify()`` leaves the image unusable, a full ``load()``.

Nothing Pillow produces is ever saved: the original stays byte for byte.

Limits. Pillow decodes complex formats in native code; a defect in it is not
contained by this module (no process isolation, deferred to E4). A JPEG whose
compressed data is damaged can still decode without error into wrong pixels:
the decoder tolerates it and nothing short of comparing the pixels detects it.
Python's warning filters are process-wide, so a concurrent request may briefly
see Pillow's decompression-bomb warning as a mere warning; the explicit pixel
check below rejects those images anyway.

Videos (external ffprobe, run by ``inspections.media_probe``):

1. size before anything else (at most 52,428,800 bytes);
2. signature: an ``ftyp`` box first with an approved major brand. The mov/mp4
   demuxer is shared by MOV, 3GP, M4A and others (ffprobe reports the same
   ``format_name`` for all of them), so forcing it proves nothing about the
   MP4-only policy; the brand is also compared with what ffprobe reports;
3. the ffprobe report: exactly one video stream and at most one audio stream,
   H.264 8-bit 4:2:0, approved profile, level up to 4.2, optional AAC-LC,
   reported duration up to 60 s, coded size within 1920x1080 in either
   orientation, quarter-turn rotation only, reported size equal to the file
   size, and every declared sample actually demuxed
   (``nb_read_packets == nb_frames``).

What this guarantees is container and stream inspection with bounded
resources. It does not prove that every frame decodes, that the reported
duration is the played duration, nor that a browser plays the file (verified
separately, in Edge, for the fixture profile: E3-TA16). Damage inside the
compressed frames is noticed only when ffprobe happens to decode the
affected data.
"""

import math

import struct
import warnings
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFile

from inspections import media_probe

# Provisional academic limits (SPEC-E3, section 7.3).
IMAGE_MAX_BYTES = 20 * 1024 * 1024  # 20 MiB = 20,971,520 bytes
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MAX_SIDE = 16_384

SIGNATURE_BYTES = 12
CONTENT_TYPE_BY_FORMAT = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}

# What Pillow raises on malformed input of these formats (checked empirically on
# truncated and mutated files); decompression bombs are handled separately.
PILLOW_FAILURES = (
    OSError,  # includes UnidentifiedImageError and "image file is truncated"
    SyntaxError,  # broken PNG chunks
    ValueError,
    EOFError,
    struct.error,
)

MESSAGES = {
    "empty": "El archivo está vacío.",
    "too_large": "La imagen supera el tamaño máximo de 20 MiB.",
    "unsupported_format": "Solo se admiten fotos JPEG, PNG o WebP.",
    "corrupt": "La imagen está dañada o incompleta y no se pudo leer.",
    "animated": "No se admiten imágenes animadas: adjunta una foto fija.",
    "multi_picture": "No se admiten fotos de varias imágenes (MPO): adjunta una foto JPEG simple.",
    "dimensions": "La imagen supera el tamaño máximo de 16 384 píxeles por lado.",
    "pixels": "La imagen supera el máximo de 40 megapíxeles.",
    "video_unavailable": "Por ahora no se pueden validar videos; intenta más tarde o adjunta fotos.",
    "video_too_large": "El video supera el tamaño máximo de 50 MiB.",
    "container": "Solo se admiten videos MP4: los MOV, 3GP, M4V u otros contenedores no se admiten.",
    "streams": "El video debe tener una sola pista de video y, como mucho, una de audio, sin subtítulos ni otras pistas.",
    "video_codec": "Solo se admiten videos H.264: los HEVC («alta eficiencia»), VP9 o AV1 no se admiten.",
    "pixel_format": "El video usa una profundidad de color o un muestreo no admitidos: se admite H.264 de 8 bits 4:2:0.",
    "profile": "El perfil H.264 del video no se admite.",
    "level": "El nivel H.264 del video supera el máximo admitido (4.2).",
    "audio_codec": "El audio del video debe ser AAC-LC.",
    "duration": "El video supera la duración máxima de 60 segundos.",
    "video_dimensions": "El video supera la resolución máxima de 1920 × 1080 (horizontal o vertical).",
    "rotation": "La rotación del video no se admite.",
    "unverifiable": "No se pudo verificar el video: puede estar dañado o incompleto.",
    "unsupported_type": "Solo se admiten fotos JPEG, PNG o WebP y videos MP4 (H.264).",
}


class EvidenceValidationError(Exception):
    """An upload is not acceptable evidence. ``message`` is a fixed Spanish text for the user."""

    def __init__(self, code: str):
        self.code = code
        self.message = MESSAGES[code]
        super().__init__(self.message)


@dataclass(frozen=True)
class ValidatedImage:
    """The detected type of a valid image: the only fact later services store (SPEC-E3, section 5.1)."""

    content_type: str


def validate_image(path: Path | str) -> ValidatedImage:
    """Validate the image stored at ``path`` or raise ``EvidenceValidationError``."""
    if ImageFile.LOAD_TRUNCATED_IMAGES:
        # A global switch would make truncated images pass the full decode below.
        raise RuntimeError("PIL.ImageFile.LOAD_TRUNCATED_IMAGES must stay False for evidence validation.")

    path = Path(path)
    size = path.stat().st_size
    if size == 0:
        raise EvidenceValidationError("empty")
    if size > IMAGE_MAX_BYTES:
        raise EvidenceValidationError("too_large")

    image_format = _format_from_signature(path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path, formats=[image_format]) as image:
                _check_structure(image, image_format)
                image.verify()
            with Image.open(path, formats=[image_format]) as image:
                image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise EvidenceValidationError("pixels") from None
    except PILLOW_FAILURES as error:
        raise EvidenceValidationError("corrupt") from error
    return ValidatedImage(content_type=CONTENT_TYPE_BY_FORMAT[image_format])


def _format_from_signature(path: Path) -> str:
    with path.open("rb") as handle:
        head = handle.read(SIGNATURE_BYTES)
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    raise EvidenceValidationError("unsupported_format")


def _check_structure(image: Image.Image, image_format: str) -> None:
    """Exact format, one frame and declared size, read from the header before any decoding."""
    if image.format == "MPO":
        raise EvidenceValidationError("multi_picture")
    if image.format != image_format:
        raise EvidenceValidationError("unsupported_format")
    if getattr(image, "n_frames", 1) != 1 or getattr(image, "is_animated", False):
        raise EvidenceValidationError("animated")
    width, height = image.size
    if not (1 <= width <= IMAGE_MAX_SIDE and 1 <= height <= IMAGE_MAX_SIDE):
        raise EvidenceValidationError("dimensions")
    if width * height > IMAGE_MAX_PIXELS:
        raise EvidenceValidationError("pixels")



# --- Videos (SPEC-E3, section 7.2; E3-TA3) ------------------------------------------------------

# Provisional academic limits (SPEC-E3, section 7.3).
VIDEO_MAX_BYTES = 50 * 1024 * 1024  # 50 MiB = 52,428,800 bytes
VIDEO_MAX_SECONDS = 60
VIDEO_MAX_LONG_SIDE = 1920
VIDEO_MAX_SHORT_SIDE = 1080
H264_MAX_LEVEL = 42  # ffprobe reports H.264 levels times ten
FULL_TURN_DEGREES = 360
QUARTER_TURN_DEGREES = 90

MP4_BRANDS = frozenset({"isom", "iso2", "iso3", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1"})
H264_PROFILES = frozenset({"Constrained Baseline", "Baseline", "Main", "High"})
H264_PIXEL_FORMATS = frozenset({"yuv420p", "yuvj420p"})


@dataclass(frozen=True)
class ValidatedVideo:
    content_type: str


def validate_video(path: Path | str) -> ValidatedVideo:
    """Validate the video stored at ``path`` or raise ``EvidenceValidationError``."""
    path = Path(path)
    size = path.stat().st_size
    if size == 0:
        raise EvidenceValidationError("empty")
    if size > VIDEO_MAX_BYTES:
        raise EvidenceValidationError("video_too_large")
    brand = _mp4_brand_from_signature(path)
    try:
        report = media_probe.probe(path)
    except media_probe.MediaProbeUnavailable:
        raise EvidenceValidationError("video_unavailable") from None
    except media_probe.ProbeFailed:
        raise EvidenceValidationError("unverifiable") from None
    evaluate_video_report(report, file_size=size, signature_brand=brand)
    return ValidatedVideo(content_type="video/mp4")


def _mp4_brand_from_signature(path: Path) -> str:
    with path.open("rb") as handle:
        head = handle.read(SIGNATURE_BYTES)
    brand = head[8:12].decode("latin-1")
    if head[4:8] != b"ftyp" or brand not in MP4_BRANDS:
        raise EvidenceValidationError("container")
    return brand


def evaluate_video_report(report: dict, *, file_size: int, signature_brand: str) -> None:
    """Judge an ffprobe report against the approved profile; checks run in the order of the codes."""
    streams, file_format = _report_parts(report)
    tags = file_format.get("tags")
    if not isinstance(tags, dict) or tags.get("major_brand") != signature_brand:
        raise EvidenceValidationError("container")

    videos = [stream for stream in streams if stream.get("codec_type") == "video"]
    audios = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if len(videos) != 1 or len(audios) > 1 or len(videos) + len(audios) != len(streams):
        raise EvidenceValidationError("streams")
    video = videos[0]

    _require(video.get("codec_name"), {"h264"}, "video_codec")
    _require(video.get("pix_fmt"), H264_PIXEL_FORMATS, "pixel_format")
    _require(video.get("profile"), H264_PROFILES, "profile")
    if _positive_int(video.get("level")) > H264_MAX_LEVEL:
        raise EvidenceValidationError("level")
    for audio in audios:
        if audio.get("codec_name") != "aac" or audio.get("profile") != "LC":
            raise EvidenceValidationError("audio_codec")

    durations = [_positive_seconds(file_format.get("duration"))]
    if "duration" in video:
        durations.append(_positive_seconds(video["duration"]))
    if max(durations) > VIDEO_MAX_SECONDS:
        raise EvidenceValidationError("duration")

    width, height = _positive_int(video.get("width")), _positive_int(video.get("height"))
    if max(width, height) > VIDEO_MAX_LONG_SIDE or min(width, height) > VIDEO_MAX_SHORT_SIDE:
        raise EvidenceValidationError("video_dimensions")
    if _rotation(video) % QUARTER_TURN_DEGREES != 0:
        raise EvidenceValidationError("rotation")

    if _positive_int(file_format.get("size"), digits=True) != file_size:
        raise EvidenceValidationError("unverifiable")
    for stream in streams:
        declared = _positive_int(stream.get("nb_frames"), digits=True)
        if _positive_int(stream.get("nb_read_packets"), digits=True) != declared:
            raise EvidenceValidationError("unverifiable")


def _report_parts(report) -> tuple[list[dict], dict]:
    streams = report.get("streams") if isinstance(report, dict) else None
    file_format = report.get("format") if isinstance(report, dict) else None
    if not isinstance(streams, list) or not isinstance(file_format, dict):
        raise EvidenceValidationError("unverifiable")
    if not all(isinstance(stream, dict) for stream in streams):
        raise EvidenceValidationError("unverifiable")
    return streams, file_format


def _require(value, allowed, code: str) -> None:
    """``value`` must be one of ``allowed``; a missing mandatory property is unverifiable, not a profile mismatch."""
    if value is None:
        raise EvidenceValidationError("unverifiable")
    if value not in allowed:
        raise EvidenceValidationError(code)


def _positive_int(value, *, digits: bool = False) -> int:
    """A positive integer; ffprobe writes counts and sizes as decimal strings (``digits``)."""
    if digits and isinstance(value, str) and value.isdecimal():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EvidenceValidationError("unverifiable")
    return value


def _positive_seconds(value) -> float:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise EvidenceValidationError("unverifiable")
    try:
        seconds = float(value)
    except ValueError:
        raise EvidenceValidationError("unverifiable") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise EvidenceValidationError("unverifiable")
    return seconds


def _rotation(video: dict) -> float:
    """The display rotation in degrees, normalized to [0, 360); 0 when none is reported."""
    side_data = video.get("side_data_list", [])
    if not isinstance(side_data, list) or not all(isinstance(entry, dict) for entry in side_data):
        raise EvidenceValidationError("unverifiable")
    rotations = [entry["rotation"] for entry in side_data if "rotation" in entry]
    if not rotations:
        return 0
    if len(rotations) > 1:
        raise EvidenceValidationError("unverifiable")
    rotation = rotations[0]
    if isinstance(rotation, bool) or not isinstance(rotation, int | float) or not math.isfinite(rotation):
        raise EvidenceValidationError("unverifiable")
    return rotation % FULL_TURN_DEGREES


# --- Either kind (E3-TA7) ----------------------------------------------------------------------------


def validate_evidence(path: Path | str) -> ValidatedImage | ValidatedVideo:
    """Route by signature to the image or video validation; anything else is refused.

    The signature only chooses the validator; acceptance always comes from the
    full validation of that kind, never from the signature.
    """
    path = Path(path)
    with path.open("rb") as handle:
        head = handle.read(SIGNATURE_BYTES)
    if head[4:8] == b"ftyp":
        return validate_video(path)
    try:
        return validate_image(path)
    except EvidenceValidationError as error:
        if error.code == "unsupported_format":  # neither an approved image nor an MP4 signature
            raise EvidenceValidationError("unsupported_type") from None
        raise
