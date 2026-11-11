"""Embedded images of a .docx plan (docs/llm-assisted-tools-architecture.md §3.9, WP1-1).

``image_anchors(document, media)`` turns the pictures the parse met in the body
(``PlanMedia.images``, in reading order) into ``PlanImageAnchor`` rows: content hash,
part, pixel size, and where the picture sits (its section and the paragraph just
before it). Deterministic, no model. Each picture is

- ``eligible``: what the transcription task (``plan.image_transcribe``) may read;
- ``skipped_decorative``: the same image as one in a page header or footer
  (``header_footer_image``), or too small to hold text (``too_small``: under
  ``MIN_LONG_EDGE_PX`` × ``MIN_SHORT_EDGE_PX`` pixels, or drawn under
  ``MIN_DISPLAY_EDGE_EMU`` on the page);
- ``unsupported_format``: no raster image the model takes (WMF, EMF, SVG, or a part
  whose type or header is unknown).

An image's id is its content (``img:`` + 16 hex of its sha256): a picture placed twice
has one id and one transcript, and its later places are marked ``repeat``. Pictures
only in headers or footers, linked (not embedded) pictures and drawn shapes have no
anchor.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from io import BytesIO
from typing import Any
from zipfile import BadZipFile, ZipFile


IMAGE_ID_PREFIX = "img:"
IMAGE_REF_PREFIX = "plan-image:"
ELIGIBLE = "eligible"
SKIPPED_DECORATIVE = "skipped_decorative"
UNSUPPORTED_FORMAT = "unsupported_format"
# What the model is sent as is; the others it takes only as PNG.
MODEL_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
CONVERTED_MEDIA_TYPES = frozenset({"image/gif", "image/bmp", "image/tiff"})
# The provider shrinks a long edge over 1600 px (openai_http.MAX_IMAGE_EDGE_PX), so a smaller
# picture is enlarged towards it, at most twice: small table text is read at that size. The
# enlargement goes as PNG, which the provider sends on unchanged (a JPEG it encodes again); one
# over MAX_ENLARGED_BYTES (a photograph) is not made and the picture goes as it is.
MODEL_EDGE_PX = 1600
MAX_ENLARGE = 2.0
MAX_ENLARGED_BYTES = 6_000_000
# How pictures are prepared for the model, part of every transcript's identity: preparing them
# another way transcribes them again.
MODEL_IMAGE_VERSION = f"edge{MODEL_EDGE_PX}-x{MAX_ENLARGE:g}-png-{MAX_ENLARGED_BYTES}"
_ENLARGED_MODES = frozenset({"1", "L", "LA", "P", "PA", "RGB", "RGBA", "CMYK", "YCbCr"})
MIN_LONG_EDGE_PX = 64
MIN_SHORT_EDGE_PX = 16
MIN_DISPLAY_EDGE_EMU = 360_000  # 1 cm
_MEDIA_TYPE_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/tif": "image/tiff"}
_UNSUPPORTED_REASONS = {
    "image/x-wmf": "wmf",
    "image/wmf": "wmf",
    "image/x-emf": "emf",
    "image/emf": "emf",
    "image/svg+xml": "svg",
}
_PAGE_PART_TYPES = ("header+xml", "footer+xml")
_IMAGE_RELATIONSHIP = "/image"


@dataclass(frozen=True, slots=True)
class ImageRef:
    """One embedded picture as the body XML names it."""

    rel_id: str
    display_long_edge_emu: int | None = None


@dataclass(frozen=True, slots=True)
class PlanImageAnchor:
    image_id: str
    sha256: str
    part_name: str  # "word/media/image4.png"
    media_type: str
    byte_size: int
    width: int | None
    height: int | None
    section_path: str
    # Paragraph just before the picture; "" when it opens the document.
    after_paragraph_id: str
    ordinal: int  # 1-based place among the body's pictures
    status: str
    reason: str | None = None
    repeat: bool = False  # an earlier place shows the same image

    @property
    def ref(self) -> str:
        return IMAGE_REF_PREFIX + self.sha256


def image_id_for(sha256: str) -> str:
    return IMAGE_ID_PREFIX + sha256[:16]


def image_anchors(document: Any, media: Iterable[Any]) -> list[PlanImageAnchor]:
    """The pictures of ``media`` (``PlanMedia`` rows with ``images``) in reading order."""

    rels = document.part.rels
    page_marks = _page_mark_hashes(document)
    anchors: list[PlanImageAnchor] = []
    first: dict[str, PlanImageAnchor] = {}
    for group in media:
        for ref in getattr(group, "images", None) or ():
            rel = rels.get(ref.rel_id)
            if rel is None or rel.is_external:
                continue
            part = rel.target_part
            blob = bytes(part.blob)
            sha = hashlib.sha256(blob).hexdigest()
            place = {
                "section_path": group.section_path,
                "after_paragraph_id": group.after_paragraph_id,
                "ordinal": len(anchors) + 1,
            }
            known = first.get(sha)
            if known is not None:
                anchors.append(replace(known, repeat=True, **place))
                continue
            media_type = _media_type(part.content_type)
            width, height = _pixel_size(blob)
            status, reason = _classify(media_type, width, height, ref.display_long_edge_emu, sha in page_marks)
            anchor = PlanImageAnchor(
                image_id=image_id_for(sha),
                sha256=sha,
                part_name=str(part.partname).lstrip("/"),
                media_type=media_type,
                byte_size=len(blob),
                width=width,
                height=height,
                status=status,
                reason=reason,
                **place,
            )
            first[sha] = anchor
            anchors.append(anchor)
    return anchors


def unique_images(anchors: Iterable[PlanImageAnchor]) -> list[PlanImageAnchor]:
    """The first place of every image, in reading order."""

    return [anchor for anchor in anchors if not anchor.repeat]


def read_image_part(docx_data: bytes, part_name: str) -> bytes:
    """The bytes of one image part of a .docx; KeyError when it has none by that name."""

    try:
        with ZipFile(BytesIO(docx_data)) as archive:
            return archive.read(part_name)
    except BadZipFile as error:
        raise KeyError(part_name) from error


def model_image(anchor: PlanImageAnchor, data: bytes) -> tuple[bytes, str]:
    """(bytes, media type) as the model takes them (prepared as ``MODEL_IMAGE_VERSION`` says).
    A picture whose long edge is under ``MODEL_EDGE_PX`` is enlarged towards it (at most
    ``MAX_ENLARGE`` times, Lanczos, onto white) and sent as PNG; a larger one, or one whose
    enlargement would pass ``MAX_ENLARGED_BYTES``, goes as it is when PNG, JPEG or WebP, else
    converted to PNG. ValueError for any other format."""

    if anchor.media_type not in MODEL_MEDIA_TYPES | CONVERTED_MEDIA_TYPES:
        raise ValueError(f"{anchor.media_type} is not sent to the model")
    from PIL import Image, ImageOps

    with Image.open(BytesIO(data)) as source:
        factor = min(MAX_ENLARGE, MODEL_EDGE_PX / max(source.size)) if source.mode in _ENLARGED_MODES else 1.0
        if factor > 1.0:
            upright = ImageOps.exif_transpose(source).convert("RGBA")
            flat = Image.new("RGB", upright.size, (255, 255, 255))
            flat.paste(upright, mask=upright.getchannel("A"))
            size = (max(1, round(flat.width * factor)), max(1, round(flat.height * factor)))
            enlarged = BytesIO()
            flat.resize(size, Image.Resampling.LANCZOS).save(enlarged, format="PNG")
            if enlarged.tell() <= MAX_ENLARGED_BYTES:
                return enlarged.getvalue(), "image/png"
        if anchor.media_type in MODEL_MEDIA_TYPES:
            return data, anchor.media_type
        converted = BytesIO()
        source.convert("RGBA").save(converted, format="PNG")
    return converted.getvalue(), "image/png"


def anchor_counts(anchors: Sequence[PlanImageAnchor]) -> dict[str, int]:
    """Distinct images by status."""

    counts = {ELIGIBLE: 0, SKIPPED_DECORATIVE: 0, UNSUPPORTED_FORMAT: 0}
    for anchor in unique_images(anchors):
        counts[anchor.status] = counts.get(anchor.status, 0) + 1
    return counts


def anchor_block(anchor: PlanImageAnchor, section: str = "") -> dict[str, Any]:
    """Where a picture sits and what it is: the position half of an image block (§3.9)."""

    block: dict[str, Any] = {"kind": "image", "image_id": anchor.image_id, "ordinal": anchor.ordinal}
    if anchor.section_path:
        block["section_path"] = anchor.section_path
    if section:
        block["section"] = section
    if anchor.after_paragraph_id:
        block["paragraph_id"] = anchor.after_paragraph_id
    block["media_type"] = anchor.media_type
    if anchor.width and anchor.height:
        block["width"], block["height"] = anchor.width, anchor.height
    if anchor.repeat:
        block["repeat"] = True
    return block


def _classify(
    media_type: str,
    width: int | None,
    height: int | None,
    display_long_edge_emu: int | None,
    page_mark: bool,
) -> tuple[str, str | None]:
    if page_mark:
        return SKIPPED_DECORATIVE, "header_footer_image"
    if media_type not in MODEL_MEDIA_TYPES | CONVERTED_MEDIA_TYPES:
        return UNSUPPORTED_FORMAT, _UNSUPPORTED_REASONS.get(media_type, "unknown_format")
    if width is None or height is None:
        if media_type != "image/webp":
            return UNSUPPORTED_FORMAT, "unreadable_image"
    elif max(width, height) < MIN_LONG_EDGE_PX or min(width, height) < MIN_SHORT_EDGE_PX:
        return SKIPPED_DECORATIVE, "too_small"
    if display_long_edge_emu is not None and display_long_edge_emu < MIN_DISPLAY_EDGE_EMU:
        return SKIPPED_DECORATIVE, "too_small"
    return ELIGIBLE, None


def _media_type(content_type: Any) -> str:
    text = str(content_type or "").strip().lower()
    return _MEDIA_TYPE_ALIASES.get(text, text)


def _pixel_size(blob: bytes) -> tuple[int | None, int | None]:
    from docx.image.image import Image as DocxImage

    try:
        image = DocxImage.from_blob(blob)
        return int(image.px_width), int(image.px_height)
    except Exception:  # noqa: BLE001 - WMF/EMF/WebP or a damaged header: size unknown
        return None, None


def _page_mark_hashes(document: Any) -> frozenset[str]:
    found: set[str] = set()
    for part in document.part.package.iter_parts():
        if not str(getattr(part, "content_type", "")).endswith(_PAGE_PART_TYPES):
            continue
        for rel in part.rels.values():
            if rel.is_external or not str(rel.reltype).endswith(_IMAGE_RELATIONSHIP):
                continue
            found.add(hashlib.sha256(bytes(rel.target_part.blob)).hexdigest())
    return frozenset(found)


__all__ = [
    "CONVERTED_MEDIA_TYPES",
    "ELIGIBLE",
    "IMAGE_ID_PREFIX",
    "IMAGE_REF_PREFIX",
    "ImageRef",
    "MAX_ENLARGED_BYTES",
    "MIN_DISPLAY_EDGE_EMU",
    "MIN_LONG_EDGE_PX",
    "MIN_SHORT_EDGE_PX",
    "MODEL_IMAGE_VERSION",
    "MODEL_MEDIA_TYPES",
    "PlanImageAnchor",
    "SKIPPED_DECORATIVE",
    "UNSUPPORTED_FORMAT",
    "anchor_block",
    "anchor_counts",
    "image_anchors",
    "image_id_for",
    "model_image",
    "read_image_part",
    "unique_images",
]
