"""PDF overlay renderer: composite per-student text onto a template page.

A certificate template is a multi-page PDF where each page is one award
variant. This module accepts a template, a 1-indexed page number, and a
``values`` mapping keyed by the same field names declared in
``CertConfig.layout.fields``, and emits a single-page PDF with the text drawn
over the template.

Design notes:
- Page size comes from the template's actual MediaBox, not from
  ``config.layout.page_size``; the config value is just a hint for authors;
  the PDF itself is the source of truth.
- Unknown values are skipped silently (makes field_name dicts forgiving).
- Empty / None values are skipped (don't draw blanks over the template).
- Wrapping is naive (splits on word boundaries, hard-wraps by char count).
  Real text measurement belongs in a later phase if we need justification.
"""

from __future__ import annotations

import textwrap
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from luonvuitoi_cert.config import CertConfig, LayoutField
from luonvuitoi_cert.engine.fonts import FontRegistry

MAX_FIELD_LENGTH = 1000
"""Upper bound on a single field's rendered text length.

Bounds rendering cost for adversarial inputs (100 KB strings took ~0.7 s in
testing) and keeps output PDFs to sane sizes. Handlers can truncate or reject
upstream; the engine enforces it as a last-resort safeguard.
"""

MAX_TEMPLATE_BYTES = 50 * 1024 * 1024
"""Reject template PDFs larger than this before parsing.

Templates are operator-supplied (config-declared paths), so this is a guard
against an accidentally-huge / pathological file blowing up per-request memory
in pypdf, not an untrusted-upload defense.
"""

VIETNAMESE_ALPHABET = (
    "AaÁáÀàẢảÃãẠạĂăẮắẰằẲẳẴẵẶặÂâẤấẦầẨẩẪẫẬậBbCcDdĐđEeÉéÈèẺẻẼẽẸẹÊêẾếỀềỂểỄễỆệGgHhIiÍíÌìỈỉĨĩỊị"
    "KkLlMmNnOoÓóÒòỎỏÕõỌọÔôỐốỒồỔổỖỗỘộƠơỚớỜờỞởỠỡỢợPpQqRrSsTtUuÚúÙùỦủŨũỤụƯưỨứỪừỬửỮữỰựVvXxYyÝýỲỳỶỷỸỹỴỵ"
)
BASIC_LATIN_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
TEMPLATE_PUNCTUATION = "-–—·…“”‘’"
_LOCALE_ALPHABETS: dict[str, str] = {
    "vi": VIETNAMESE_ALPHABET,
    "en": BASIC_LATIN_ALPHABET,
}
MAX_MISSING_GLYPHS_REPORTED = 12
"""How many missing characters the error message spells out before ``(+N more)``."""


class OverlayError(Exception):
    """Raised when a rendering request can't be fulfilled (missing template, bad page)."""


def required_glyphs(locale: str) -> str:
    """Text every configured font must cover for ``locale`` (alphabet + template punctuation)."""
    return _LOCALE_ALPHABETS.get(locale, BASIC_LATIN_ALPHABET) + TEMPLATE_PUNCTUATION


def missing_glyphs_in(text: str, cmap: Mapping[int, int]) -> str:
    """Return distinct non-whitespace characters in ``text`` absent from ``cmap``.

    Pure lookup over ReportLab's parsed ``face.charToGlyph`` map. An empty
    result means full coverage for ``text``.
    """
    missing: list[str] = []
    seen: set[str] = set()
    for ch in text:
        if ch.isspace() or ch in seen:
            continue
        seen.add(ch)
        if ord(ch) not in cmap:
            missing.append(ch)
    return "".join(missing)


def missing_glyph_error(font_file: str, missing: str, locale: str) -> str:
    """Build the single error message used by the boot guard and render-time refusal."""
    shown = ", ".join(repr(ch) for ch in missing[:MAX_MISSING_GLYPHS_REPORTED])
    extra = len(missing) - MAX_MISSING_GLYPHS_REPORTED
    more = f" (+{extra} more)" if extra > 0 else ""
    return (
        f"font file {font_file!r} lacks glyphs for: {shown}{more}; "
        f"configure a font with full coverage for locale {locale!r}"
    )


def font_coverage_errors(config: CertConfig, project_root: str | Path) -> list[str]:
    """Check every configured font covers the locale alphabet; return one message per gap.

    Call at boot before serving: a font that lacks glyphs would otherwise draw
    blank boxes with no error. Raises :class:`FontRegistryError` if a declared
    font file is missing or invalid.
    """
    registry = FontRegistry(config, project_root)
    required = required_glyphs(config.project.locale)
    errors: list[str] = []
    for font_key, font_file in config.fonts.items():
        missing = missing_glyphs_in(required, registry.cmap(font_key))
        if missing:
            errors.append(missing_glyph_error(font_file, missing, config.project.locale))
    return errors


@dataclass(slots=True)
class OverlayRequest:
    """All inputs the renderer needs to produce one certificate page."""

    config: CertConfig
    project_root: Path
    round_id: str
    page_number: int
    """1-indexed page number inside the round's template PDF."""
    values: dict[str, str] = field(default_factory=dict)
    """Field name → text to draw. Keys must match ``config.layout.fields``."""
    qr_png_bytes: bytes | None = None
    """If supplied, drawn at ``config.features.qr_verify.{x, y, size_pt}``.

    The caller is responsible for generating and signing the QR; the renderer
    only pastes the image. Keeps the engine ignorant of crypto so QR-disabled
    projects don't pay for ``cryptography`` imports.
    """


def _resolve_template(request: OverlayRequest) -> Path:
    for r in request.config.rounds:
        if r.id == request.round_id:
            path = (request.project_root / r.pdf).resolve()
            if not path.exists():
                raise OverlayError(f"template PDF missing: {path} (round={r.id!r})")
            return path
    raise OverlayError(
        f"round_id {request.round_id!r} not found in config.rounds "
        f"(available: {[r.id for r in request.config.rounds]})"
    )


def _draw_text(c: canvas.Canvas, text: str, spec: LayoutField) -> None:
    """Render one field with the configured alignment + wrapping."""
    lines = textwrap.wrap(text, width=spec.wrap) if spec.wrap else [text]
    line_height = spec.size * 1.2
    # Multiline: draw first line at spec.y, subsequent lines below (descending y).
    for i, line in enumerate(lines):
        y = spec.y - i * line_height
        if spec.align == "center":
            c.drawCentredString(spec.x, y, line)
        elif spec.align == "right":
            c.drawRightString(spec.x, y, line)
        else:
            c.drawString(spec.x, y, line)


def render_certificate_bytes(
    request: OverlayRequest,
    font_registry: FontRegistry | None = None,
) -> bytes:
    """Return a one-page PDF with ``request.values`` drawn over the template page.

    If ``font_registry`` is None, a fresh one is constructed from the request's
    config + project_root. Reuse registries across requests (they're
    process-local caches) to avoid re-parsing TTF files.
    """
    template_path = _resolve_template(request)
    template_size = template_path.stat().st_size
    if template_size > MAX_TEMPLATE_BYTES:
        raise OverlayError(
            f"template PDF too large ({template_size} > {MAX_TEMPLATE_BYTES} bytes): {template_path.name}"
        )
    reader = PdfReader(str(template_path))
    if request.page_number < 1 or request.page_number > len(reader.pages):
        raise OverlayError(
            f"page_number {request.page_number} out of range for {template_path.name} "
            f"(1..{len(reader.pages)})"
        )
    template_page = reader.pages[request.page_number - 1]
    pw = float(template_page.mediabox.width)
    ph = float(template_page.mediabox.height)

    fonts = font_registry or FontRegistry(request.config, request.project_root)
    overlay_buf = BytesIO()
    c = canvas.Canvas(overlay_buf, pagesize=(pw, ph))

    for field_name, value in request.values.items():
        spec = request.config.layout.fields.get(field_name)
        if spec is None or value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if len(text) > MAX_FIELD_LENGTH:
            raise OverlayError(
                f"value for field {field_name!r} exceeds MAX_FIELD_LENGTH "
                f"({len(text)} > {MAX_FIELD_LENGTH}); truncate upstream"
            )
        psname = fonts.ensure_loaded(spec.font)
        missing = missing_glyphs_in(text, fonts.cmap(spec.font))
        if missing:
            # ReportLab draws a blank/.notdef box with no error. Refuse the
            # whole render so a Latin-only font can never silently mangle names.
            raise OverlayError(
                missing_glyph_error(request.config.fonts[spec.font], missing, request.config.project.locale)
            )
        c.setFont(psname, spec.size)
        c.setFillColor(HexColor(spec.color))
        _draw_text(c, text, spec)

    if request.qr_png_bytes:
        qr_cfg = request.config.features.qr_verify
        c.drawImage(
            ImageReader(BytesIO(request.qr_png_bytes)),
            qr_cfg.x,
            qr_cfg.y,
            width=qr_cfg.size_pt,
            height=qr_cfg.size_pt,
            preserveAspectRatio=True,
            mask="auto",
        )

    c.showPage()
    c.save()
    overlay_buf.seek(0)

    # Merge the overlay onto a writer-owned page: add_page deep-clones the
    # template into the writer, so writer.pages[0] is a distinct object and
    # merging onto it can't mutate the reader-owned source page.
    writer = PdfWriter()
    writer.add_page(template_page)
    overlay_page = PdfReader(overlay_buf).pages[0]
    writer.pages[0].merge_page(overlay_page)

    out = BytesIO()
    writer.write(out)
    return out.getvalue()
