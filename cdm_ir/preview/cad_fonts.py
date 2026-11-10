"""Shared CAD font service: STYLE ``font_file`` / ``bigfont_file`` → SHX/TTF on disk.

Preview, extractors, and later tools should import this module rather than
reimplementing STYLE lookup. Resolves fonts (user CAD Fonts directory first),
computes cap-height / ideograph metrics, parses MTEXT, and measures or draws
glyphs. STYLE 字体落地：SHX 轮廓（含 bigfont）+ 找到的 TTF。找不到文件才退。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

from matplotlib import font_manager
from matplotlib.patches import PathPatch
from matplotlib.text import TextPath
from matplotlib.transforms import Affine2D

from cdm_ir.preview.style import INK

__all__ = [
    "USER_CAD_FONTS",
    "ResolvedFont",
    "TextRun",
    "cad_baseline_spacing",
    "draw_cad_glyphs",
    "font_file_index",
    "glyph_bbox_height",
    "glyph_cap_height",
    "glyph_ink_box",
    "header_ltscale",
    "measure_run",
    "measure_text",
    "parse_mtext",
    "resolve_cad_font",
    "wait_for_preferred_font",
    "world_per_font_unit",
    "wrap_plain_text",
    "wrap_runs",
]

USER_CAD_FONTS = Path.home() / "Library/Application Support/Autodesk/CAD Fonts"
_ACAD_FONTS = Path(
    "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app/Contents/Resources/Fonts"
)
_FONT_DIRS = (
    USER_CAD_FONTS,
    _ACAD_FONTS / "shx",
    _ACAD_FONTS / "ttf",
    Path("/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app/Contents/Resources/Support"),
    Path("/Applications/Microsoft Word.app/Contents/Resources/DFonts"),
    Path("/Applications/Microsoft Excel.app/Contents/Resources/DFonts"),
    Path("/Applications/Microsoft PowerPoint.app/Contents/Resources/DFonts"),
    Path.home() / "Library/Fonts",
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts"),
    Path("/System/Library/Fonts/Supplemental"),
    Path.home() / "python-file/excel-operation",
)
_SYNONYMS = {
    "tssdeng": ("tssdeng.shx",),
    "tssdeng2": ("tssdeng2.shx",),
    "txt": ("txt.shx", "simplex.shx"),
    "simplex": ("simplex.shx", "txt.shx"),
    "hztxt": ("hztxt.shx", "tssdchn.shx", "gbcbig.shx"),
    "tssdchn": ("tssdchn.shx", "hztxt.shx", "gbcbig.shx"),
    "gbenor": ("gbenor.shx", "simplex.shx"),
    "gbcbig": ("gbcbig.shx", "hztxt.shx", "tssdchn.shx"),
    "chineset": ("chineset.shx", "gbcbig.shx"),
    "simhei": ("SimHei.ttf", "simhei.ttf"),
    "simsun": ("Simsun.ttc", "simsun.ttc", "simsun.ttf", "simsunb.ttf"),
    "pkpmeng": ("pkpmeng.shx", "simplex.shx", "txt.shx"),
    "pkpmchn": ("pkpmchn.shx", "hztxt.shx", "tssdchn.shx", "gbcbig.shx"),
}
_SHX_SPECIALS = {
    "φ": (216, 248, 127),
    "Φ": (216, 248, 127),
    "∅": (216, 248),
    "ø": (248, 216),
    "Ø": (216, 248),
    "°": (176,),
    "±": (177,),
}
_MTEXT_TOKEN = re.compile(
    r"\\P|\\~|\\{|\\}|[{}]|\\[AQfFcChHwW][^;]*;|\\[LlOoKk]|%%[cCdDpPuU]"
)
# Empty STYLE / missing bigfont: same stick fonts as plan TEXT. Do not fall
# through to Songti/SimHei unless the STYLE actually names a TTF.
_DEFAULT_SHX_FILE = "tssdeng.shx"
_DEFAULT_BIGFONT_FILE = "hztxt.shx"


@dataclass(frozen=True)
class ResolvedFont:
    font_file: str
    bigfont_file: str
    primary_path: str | None
    bigfont_path: str | None
    primary_kind: str  # shx / ttf / missing
    bigfont_kind: str


@dataclass
class TextRun:
    text: str
    height_scale: float = 1.0
    width_factor: float | None = None
    font_file: str | None = None
    bigfont_file: str | None = None


def wait_for_preferred_font(name: str = "tssdeng.shx", timeout: float = 12.0) -> Path | None:
    """Stat the user CAD Fonts file. Sibling installs land here; index cache is cleared."""

    import time

    path = USER_CAD_FONTS / name
    deadline = time.time() + max(timeout, 0.0)
    while True:
        if path.is_file():
            font_file_index.cache_clear()
            return path
        if time.time() >= deadline:
            return None
        time.sleep(0.4)


def header_ltscale(header: Any) -> float:
    if not isinstance(header, dict):
        return 1.0
    for key in ("LTSCALE", "$LTSCALE", "ltscale"):
        if header.get(key) is not None:
            try:
                return float(header[key])
            except (TypeError, ValueError):
                continue
    return 1.0


@lru_cache(maxsize=1)
def font_file_index() -> dict[str, str]:
    found: dict[str, str] = {}
    for folder in _FONT_DIRS:
        if not folder.is_dir():
            continue
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for path in entries:
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".shx", ".shp", ".ttf", ".ttc", ".otf"}:
                continue
            found.setdefault(path.name.lower(), str(path))
    return found


def resolve_cad_font(font_file: str = "", bigfont_file: str = "") -> ResolvedFont:
    primary_name = str(font_file or "").strip() or _DEFAULT_SHX_FILE
    primary = _resolve_one(primary_name, chinese=False)
    kind = "shx" if primary[0] and Path(primary[0]).suffix.lower() in {".shx", ".shp"} else (
        "ttf" if primary[0] else "missing"
    )
    big_name = str(bigfont_file or "").strip()
    if not big_name and kind == "shx":
        big_name = _DEFAULT_BIGFONT_FILE
    big = _resolve_one(big_name, chinese=True) if big_name else (None, "missing")
    big_kind = "shx" if big[0] and Path(big[0]).suffix.lower() in {".shx", ".shp"} else (
        "ttf" if big[0] else "missing"
    )
    return ResolvedFont(
        font_file=str(font_file or ""),
        bigfont_file=str(bigfont_file or ""),
        primary_path=primary[0],
        bigfont_path=big[0],
        primary_kind=kind,
        bigfont_kind=big_kind,
    )


def parse_mtext(raw: str) -> list[TextRun]:
    text = str(raw or "")
    if not text:
        return []
    runs: list[TextRun] = []
    current = TextRun(text="")
    stack: list[TextRun] = []

    def flush() -> None:
        if current.text:
            runs.append(
                TextRun(
                    text=current.text,
                    height_scale=current.height_scale,
                    width_factor=current.width_factor,
                    font_file=current.font_file,
                    bigfont_file=current.bigfont_file,
                )
            )
            current.text = ""

    index = 0
    length = len(text)
    while index < length:
        match = _MTEXT_TOKEN.match(text, index)
        if match is None:
            current.text += text[index]
            index += 1
            continue
        token = match.group(0)
        index = match.end()
        if token == "\\P":
            current.text += "\n"
        elif token == "\\~":
            current.text += " "
        elif token == "{":
            flush()
            stack.append(
                TextRun(
                    text="",
                    height_scale=current.height_scale,
                    width_factor=current.width_factor,
                    font_file=current.font_file,
                    bigfont_file=current.bigfont_file,
                )
            )
        elif token in ("}", "\\}"):
            flush()
            if stack:
                saved = stack.pop()
                current.height_scale = saved.height_scale
                current.width_factor = saved.width_factor
                current.font_file = saved.font_file
                current.bigfont_file = saved.bigfont_file
        elif token.startswith("\\H") or token.startswith("\\h"):
            flush()
            current.height_scale = _mtext_height_scale(token[2:-1], current.height_scale)
        elif token.startswith("\\W") or token.startswith("\\w"):
            flush()
            try:
                current.width_factor = float(token[2:-1].rstrip("xX"))
            except ValueError:
                pass
        elif token.startswith("\\F") or token.startswith("\\f"):
            flush()
            primary, big = _mtext_font_pair(token[2:-1])
            if primary:
                current.font_file = primary
            if big:
                current.bigfont_file = big
        elif token in ("%%c", "%%C"):
            current.text += "φ"
        elif token == "%%d":
            current.text += "°"
        elif token == "%%p":
            current.text += "±"
        elif token in ("%%u", "%%U"):
            continue
        # \\C colour, \\A, \\Q, underline: ignore
    flush()
    return [item for item in runs if item.text]


def wrap_runs(runs: Sequence[TextRun], *, rect_width: float, height: float, width_factor: float, resolved: ResolvedFont) -> list[list[TextRun]]:
    if rect_width <= 1e-9:
        return _split_runs_on_newlines(runs)
    lines: list[list[TextRun]] = []
    current: list[TextRun] = []
    used = 0.0
    for run in runs:
        for chunk in _split_keep_newline(run):
            if chunk.text == "\n":
                lines.append(current or [TextRun(text="")])
                current, used = [], 0.0
                continue
            pieces = _wrap_run(chunk, rect_width, used, height, width_factor, resolved)
            for index, piece in enumerate(pieces):
                if index:
                    lines.append(current)
                    current, used = [], 0.0
                current.append(piece)
                used += measure_run(piece, height, width_factor, resolved)
    if current:
        lines.append(current)
    return lines or [[]]


def measure_run(run: TextRun, height: float, width_factor: float, resolved: ResolvedFont) -> float:
    text = run.text.replace("\n", "")
    if not text:
        return 0.0
    scale = height * run.height_scale
    factor = run.width_factor if run.width_factor and run.width_factor > 0 else width_factor
    font = resolve_cad_font(run.font_file or resolved.font_file, run.bigfont_file or resolved.bigfont_file)
    return _measure_string(text, scale, factor, font)


def measure_text(
    text: str,
    height: float,
    *,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    resolved: ResolvedFont | None = None,
) -> float:
    """World-unit advance width of ``text`` under the resolved STYLE."""

    font = resolved or resolve_cad_font(font_file, bigfont_file)
    return _measure_string(str(text or ""), height, width_factor, font)


def glyph_ink_box(
    text: str,
    height: float,
    *,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    is_mtext: bool = False,
) -> tuple[float, float]:
    """Local-space (ymin, ymax) of drawn ink after STYLE cap/ideograph scale."""

    resolved = resolve_cad_font(font_file, bigfont_file)
    runs = parse_mtext(text) if is_mtext else [TextRun(text=_decode_simple(text))]
    runs = [item for item in runs if item.text] or [TextRun(text=_decode_simple(text))]
    laid = [
        _layout_line(line, height, width_factor, resolved)
        for line in wrap_runs(runs, rect_width=0.0, height=height, width_factor=width_factor, resolved=resolved)
    ]
    ymin: float | None = None
    ymax: float | None = None
    for line in laid:
        for _kind, path in line["patches"]:
            if path is None:
                continue
            ext = path.get_extents()
            ymin = float(ext.y0) if ymin is None else min(ymin, float(ext.y0))
            ymax = float(ext.y1) if ymax is None else max(ymax, float(ext.y1))
    if ymin is None or ymax is None:
        return (0.0, 0.0)
    return (ymin, ymax)


def glyph_bbox_height(
    text: str,
    height: float,
    *,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    is_mtext: bool = False,
) -> float:
    """World-unit Path bbox height after cap-height scale. For tests / measurement."""

    ymin, ymax = glyph_ink_box(
        text,
        height,
        width_factor=width_factor,
        font_file=font_file,
        bigfont_file=bigfont_file,
        is_mtext=is_mtext,
    )
    return max(0.0, ymax - ymin)


def glyph_cap_height(
    text: str,
    height: float,
    *,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    is_mtext: bool = False,
) -> float:
    """Latin ``H`` / CJK ``中`` cap as drawn for this line.

    STYLE metric times this line's Y scale. Parentheses, slash, ``Φ``, and fill
    overflow must not change it. If layout ever squeezes by that string's ink
    box, the recovered cap shrinks and tests fail.
    """

    resolved = resolve_cad_font(font_file, bigfont_file)
    runs = parse_mtext(text) if is_mtext else [TextRun(text=_decode_simple(text))]
    runs = [item for item in runs if item.text] or [TextRun(text=_decode_simple(text))]
    lines = wrap_runs(
        runs,
        rect_width=0.0,
        height=height,
        width_factor=width_factor,
        resolved=resolved,
    )
    line = lines[0] if lines else []
    laid = _layout_line(line, height, width_factor, resolved)
    raw_patches: list[tuple[str, Any]] = []
    probe_height = height
    probe_font = resolved
    letters: list[str] = []
    for run in line:
        font = resolve_cad_font(run.font_file or resolved.font_file, run.bigfont_file or resolved.bigfont_file)
        scale = height * run.height_scale
        factor = run.width_factor if run.width_factor and run.width_factor > 0 else width_factor
        probe_height = scale
        probe_font = font
        letters.extend(char for char in run.text if not char.isspace())
        for kind, path, _advance in _string_glyphs(run.text, scale, factor, font):
            if path is not None:
                raw_patches.append((kind, path))
    cjk = bool(letters) and all(ord(char) > 127 and char not in _SHX_SPECIALS for char in letters)
    probe = "中" if cjk else "H"
    probe_patches = [
        (kind, path)
        for kind, path, _advance in _string_glyphs(probe, probe_height, 1.0, probe_font)
        if path is not None
    ]
    _probe_ymin, probe_ymax = _patches_ink_y(probe_patches)
    cap = float(probe_ymax) if probe_ymax is not None else float(height)
    raw_ymin, raw_ymax = _patches_ink_y(raw_patches)
    laid_ymin, laid_ymax = _patches_ink_y(laid["patches"])
    if raw_ymin is None or raw_ymax is None or laid_ymin is None or laid_ymax is None:
        return cap
    raw_span = raw_ymax - raw_ymin
    laid_span = laid_ymax - laid_ymin
    if raw_span <= 1e-9:
        return cap
    return cap * (laid_span / raw_span)


def wrap_plain_text(text: str, *, rect_width: float, height: float, width_factor: float, resolved: ResolvedFont) -> list[str]:
    runs = parse_mtext(text) or [TextRun(text=text)]
    lines = wrap_runs(runs, rect_width=rect_width, height=height, width_factor=width_factor, resolved=resolved)
    return ["".join(run.text for run in line) for line in lines]


def draw_cad_glyphs(
    axis,
    *,
    text: str,
    origin: tuple[float, float],
    height: float,
    rotation_deg: float,
    horiz: int = 0,
    vert: int = 0,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    rect_width: float = 0.0,
    line_spacing: float | None = None,
    is_mtext: bool = False,
    ink: str = INK,
    stroke_width: float = 0.45,
    snap: bool = True,
) -> None:
    resolved = resolve_cad_font(font_file, bigfont_file)
    runs = parse_mtext(text) if is_mtext else [TextRun(text=_decode_simple(text))]
    runs = [item for item in runs if item.text] or [TextRun(text=_decode_simple(text))]
    spacing = cad_baseline_spacing(height, is_mtext=is_mtext, explicit=line_spacing)
    lines = wrap_runs(
        runs,
        rect_width=rect_width if is_mtext else 0.0,
        height=height,
        width_factor=width_factor,
        resolved=resolved,
    )
    laid = [_layout_line(line, height, width_factor, resolved) for line in lines]
    if not any(item["width"] > 0 or item["patches"] for item in laid):
        return
    block_width = max((item["width"] for item in laid), default=0.0)
    block_height = height + spacing * max(len(laid) - 1, 0)
    x0 = 0.0
    if horiz == 1:
        x0 = -block_width / 2.0
    elif horiz == 2:
        x0 = -block_width
    if vert == 3:
        y0 = -height
    elif vert == 2:
        y0 = -block_height / 2.0
    elif vert == 1:
        y0 = -block_height + (height * 0.15)
    else:
        y0 = 0.0
    for index, line in enumerate(laid):
        line_x = x0
        if horiz == 1:
            line_x = x0 + (block_width - line["width"]) / 2.0
        elif horiz == 2:
            line_x = x0 + (block_width - line["width"])
        line_y = y0 - index * spacing
        transform = (
            Affine2D()
            .translate(line_x, line_y)
            .rotate_deg(rotation_deg)
            .translate(origin[0], origin[1])
            + axis.transData
        )
        for _kind, path in line["patches"]:
            snap_kw = {"snap": True} if snap else {}
            axis.add_patch(
                PathPatch(
                    path,
                    transform=transform,
                    facecolor=ink,
                    edgecolor=ink,
                    lw=0,
                    antialiased=True,
                    zorder=6,
                    **snap_kw,
                )
            )


def _resolve_one(name: str, *, chinese: bool) -> tuple[str | None, str]:
    wanted = str(name or "").strip()
    if not wanted:
        return (None, "missing")
    preferred = _preferred_dir_lookup(wanted)
    if preferred:
        return preferred, Path(preferred).suffix.lower().lstrip(".")
    index = font_file_index()
    for candidate in _name_candidates(wanted, chinese=chinese):
        path = index.get(candidate.lower())
        if path:
            return path, Path(path).suffix.lower().lstrip(".")
        direct = Path(candidate)
        if direct.is_file():
            return str(direct), direct.suffix.lower().lstrip(".")
    return (None, "missing")


def _preferred_dir_lookup(name: str) -> str | None:
    """Always stat the user CAD Fonts folder so a just-copied SHX wins over simplex."""

    folder = USER_CAD_FONTS
    if not folder.is_dir():
        return None
    raw = str(name or "").strip().strip("'\"")
    stem = Path(raw).stem or raw
    suffix = Path(raw).suffix
    candidates = [Path(raw).name]
    if suffix:
        candidates.append(f"{stem}{suffix}")
    else:
        candidates.extend([f"{stem}.shx", f"{stem}.ttf", f"{stem}.ttc", f"{stem}.otf"])
    seen: set[str] = set()
    for item in candidates:
        token = item.lower()
        if not item or token in seen:
            continue
        seen.add(token)
        path = folder / item
        if path.is_file():
            return str(path)
        match = next((entry for entry in folder.iterdir() if entry.is_file() and entry.name.lower() == token), None)
        if match is not None:
            return str(match)
    return None


def _name_candidates(name: str, *, chinese: bool) -> list[str]:
    raw = name.strip().strip("'\"")
    stem = Path(raw).stem or raw
    suffix = Path(raw).suffix
    out: list[str] = [raw, Path(raw).name]
    if suffix:
        out.append(Path(raw).name)
    else:
        out.extend([f"{stem}.shx", f"{stem}.ttf", f"{stem}.ttc", f"{stem}.otf"])
    key = stem.lower()
    out.extend(_SYNONYMS.get(key, ()))
    if chinese and key not in _SYNONYMS:
        out.extend(("hztxt.shx", "tssdchn.shx", "gbcbig.shx", "Simsun.ttc", "SimHei.ttf"))
    if not chinese and key in {"txt", ""}:
        out.extend(("simplex.shx", "txt.shx"))
    seen: set[str] = set()
    unique: list[str] = []
    for item in out:
        token = item.lower()
        if token in seen or not item:
            continue
        seen.add(token)
        unique.append(item)
    return unique


def cad_baseline_spacing(
    height: float,
    *,
    is_mtext: bool,
    factor: float = 1.0,
    explicit: float | None = None,
) -> float:
    """MTEXT default is AutoCAD single spacing: 5/3 × height × factor. TEXT is 1× height."""

    if explicit is not None and explicit > 0:
        return float(explicit)
    scale = factor if factor and factor > 0 else 1.0
    if is_mtext:
        return (5.0 / 3.0) * height * scale
    return height * scale


def _glyph_display_stroke(axis, height: float, cap_points: float) -> float:
    """Kept for PresenterStyle.glyph_stroke_width callers; SHX now fills, lw=0."""

    cap = max(float(cap_points or 0.0), 0.0)
    data_width = max(float(height) * 0.02, 1e-9)
    try:
        p0 = axis.transData.transform((0.0, 0.0))
        p1 = axis.transData.transform((0.0, data_width))
        pixels = abs(float(p1[1]) - float(p0[1]))
        dpi = float(getattr(axis.figure, "dpi", 100.0) or 100.0)
        points = pixels * 72.0 / dpi
    except (AttributeError, TypeError, ValueError):
        points = min(cap, 0.2) if cap else 0.2
    thin = max(0.08, points)
    return min(cap, thin) if cap > 0 else thin


# Cap (Latin H / CJK 中) maps to CAD height. Same factor for every string on
# that STYLE — never 0.94 × this line's ink box.
_CAP_TO_HEIGHT = 1.0
# Stick weight as a fraction of CAD height. 0.16 made 图签/附注/轴号 look bold.
_FILL_PEN_RATIO = 0.09
# Drawing-unit cap so h=500 附注 / h=600 轴号 / h=800 节点 keep the same
# stick as h=300 梁号. Not an inside-vs-outside-grid test.
_FILL_PEN_CAP = 27.0
# Uniform STYLE shrink (every string). Decoupled from the pen ratio so a
# thinner ribbon does not enlarge the centerline. Parentheses are not a
# per-string fit factor.
_SHX_FILL_LINE_FIT = 0.82


def world_per_font_unit(
    height: float,
    font_path: str | None,
    *,
    kind: str,
    cjk: bool = False,
) -> float:
    """World units per font unit from STYLE: Latin cap ``H`` or CJK body ``中``."""

    cap = float(height) * _CAP_TO_HEIGHT
    if cap <= 0:
        return 0.0
    if kind == "shx" and font_path:
        units = _shx_line_units(font_path)
        return (cap * _SHX_FILL_LINE_FIT) / units
    unit = _ttf_ideograph_height(font_path) if cjk else _ttf_cap_height(font_path)
    return cap / max(unit, 1e-9)


def _shx_fill_pen(height: float) -> float:
    """Stick-font ribbon width in drawing units. Same rule for every SHX string."""

    raw = max(float(height) * _FILL_PEN_RATIO, 0.0)
    if _FILL_PEN_CAP > 0:
        return min(raw, _FILL_PEN_CAP)
    return raw


def _segment_ribbon(
    start: tuple[float, float], end: tuple[float, float], half: float
) -> list[tuple[float, float]] | None:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-12 or half <= 0:
        return None
    nx = -dy / length * half
    ny = dx / length * half
    return [
        (start[0] + nx, start[1] + ny),
        (end[0] + nx, end[1] + ny),
        (end[0] - nx, end[1] - ny),
        (start[0] - nx, start[1] - ny),
    ]


def _shx_path_to_fill(path: Any, pen: float) -> Any:
    """Turn open SHX centerlines into closed fill ribbons (same ink as TTF)."""

    from matplotlib.path import Path as MPath

    if path is None or pen <= 0:
        return path
    verts = path.vertices
    codes = path.codes
    if verts is None or codes is None or len(verts) == 0:
        return path
    half = pen * 0.5
    quads: list[list[tuple[float, float]]] = []
    prev: tuple[float, float] | None = None
    for vertex, code in zip(verts, codes):
        point = (float(vertex[0]), float(vertex[1]))
        kind = int(code)
        if kind == MPath.MOVETO:
            prev = point
            continue
        if kind == MPath.LINETO and prev is not None:
            ribbon = _segment_ribbon(prev, point, half)
            if ribbon is not None:
                quads.append(ribbon)
            prev = point
            continue
        prev = point
    if not quads:
        return path
    out_v: list[tuple[float, float]] = []
    out_c: list[int] = []
    for quad in quads:
        out_v.extend((quad[0], quad[1], quad[2], quad[3], quad[0]))
        out_c.extend((MPath.MOVETO, MPath.LINETO, MPath.LINETO, MPath.LINETO, MPath.CLOSEPOLY))
    return MPath(out_v, out_c)


def _patches_ink_y(patches: Sequence[tuple[str, Any]]) -> tuple[float | None, float | None]:
    ymin: float | None = None
    ymax: float | None = None
    for _kind, path in patches:
        if path is None:
            continue
        ext = path.get_extents()
        ymin = float(ext.y0) if ymin is None else min(ymin, float(ext.y0))
        ymax = float(ext.y1) if ymax is None else max(ymax, float(ext.y1))
    return ymin, ymax


def _mtext_height_scale(body: str, current: float) -> float:
    text = body.strip()
    relative = text.lower().endswith("x")
    try:
        value = float(text[:-1] if relative else text)
    except ValueError:
        return current
    if relative:
        return current * value
    return value if value > 0 else current


def _mtext_font_pair(body: str) -> tuple[str, str]:
    token = body.split("|", 1)[0]
    if "," in token:
        primary, big = token.split(",", 1)
        return primary.strip(), big.strip()
    return token.strip(), ""


def _decode_simple(raw: str) -> str:
    text = str(raw or "")
    text = text.replace("%%132", "φ").replace("%%c", "φ").replace("%%C", "φ")
    text = text.replace("%%d", "°").replace("%%p", "±").replace("%%u", "")
    text = text.replace("\\P", "\n").replace("\\~", " ")
    return text


def _split_runs_on_newlines(runs: Sequence[TextRun]) -> list[list[TextRun]]:
    lines: list[list[TextRun]] = [[]]
    for run in runs:
        parts = run.text.split("\n")
        for index, part in enumerate(parts):
            if index:
                lines.append([])
            if part:
                lines[-1].append(
                    TextRun(
                        text=part,
                        height_scale=run.height_scale,
                        width_factor=run.width_factor,
                        font_file=run.font_file,
                        bigfont_file=run.bigfont_file,
                    )
                )
    return lines or [[]]


def _split_keep_newline(run: TextRun) -> list[TextRun]:
    if "\n" not in run.text:
        return [run]
    out: list[TextRun] = []
    parts = run.text.split("\n")
    for index, part in enumerate(parts):
        if part:
            out.append(
                TextRun(
                    text=part,
                    height_scale=run.height_scale,
                    width_factor=run.width_factor,
                    font_file=run.font_file,
                    bigfont_file=run.bigfont_file,
                )
            )
        if index < len(parts) - 1:
            out.append(TextRun(text="\n", height_scale=run.height_scale))
    return out


def _wrap_run(
    run: TextRun,
    rect_width: float,
    used: float,
    height: float,
    width_factor: float,
    resolved: ResolvedFont,
) -> list[TextRun]:
    if measure_run(run, height, width_factor, resolved) + used <= rect_width + 1e-9:
        return [run]
    chunks: list[TextRun] = []
    buf = ""
    for char in run.text:
        trial = buf + char
        piece = TextRun(
            text=trial,
            height_scale=run.height_scale,
            width_factor=run.width_factor,
            font_file=run.font_file,
            bigfont_file=run.bigfont_file,
        )
        width = measure_run(piece, height, width_factor, resolved)
        limit = rect_width if not buf else rect_width - used
        if buf and width > max(limit, 1e-9):
            chunks.append(
                TextRun(
                    text=buf,
                    height_scale=run.height_scale,
                    width_factor=run.width_factor,
                    font_file=run.font_file,
                    bigfont_file=run.bigfont_file,
                )
            )
            buf = char
            used = 0.0
        else:
            buf = trial
    if buf:
        chunks.append(
            TextRun(
                text=buf,
                height_scale=run.height_scale,
                width_factor=run.width_factor,
                font_file=run.font_file,
                bigfont_file=run.bigfont_file,
            )
        )
    return chunks or [run]


def _layout_line(
    runs: Sequence[TextRun],
    height: float,
    width_factor: float,
    resolved: ResolvedFont,
) -> dict[str, Any]:
    patches: list[tuple[str, Any]] = []
    cursor = 0.0
    for run in runs:
        font = resolve_cad_font(run.font_file or resolved.font_file, run.bigfont_file or resolved.bigfont_file)
        scale = height * run.height_scale
        factor = run.width_factor if run.width_factor and run.width_factor > 0 else width_factor
        for kind, path, advance in _string_glyphs(run.text, scale, factor, font):
            if path is not None:
                from matplotlib.transforms import Affine2D as _A

                shifted = path.transformed(_A().translate(cursor, 0.0))
                patches.append((kind, shifted))
            cursor += advance
    return {"width": cursor, "patches": patches}


def _measure_string(text: str, height: float, width_factor: float, resolved: ResolvedFont) -> float:
    return sum(advance for _kind, _path, advance in _string_glyphs(text, height, width_factor, resolved))


def _string_glyphs(
    text: str, height: float, width_factor: float, resolved: ResolvedFont
) -> Iterable[tuple[str, Any, float]]:
    if not text:
        return
    factor = width_factor if width_factor > 0 else 1.0
    if resolved.primary_kind == "ttf" and not resolved.bigfont_path:
        yield _ttf_line(text, height, factor, resolved.primary_path)
        return
    buffer = []
    for char in text:
        if _use_bigfont(char, resolved):
            if buffer:
                yield from _flush_ascii("".join(buffer), height, factor, resolved)
                buffer = []
            glyph = _cjk_glyph(char, height, factor, resolved)
            if glyph is not None:
                yield glyph
            continue
        if resolved.primary_kind == "shx" and (ord(char) < 128 or char in _SHX_SPECIALS):
            buffer.append(char)
            continue
        if buffer:
            yield from _flush_ascii("".join(buffer), height, factor, resolved)
            buffer = []
        yield _ttf_line(char, height, factor, resolved.primary_path or _fallback_ttf())
    if buffer:
        yield from _flush_ascii("".join(buffer), height, factor, resolved)


def _use_bigfont(char: str, resolved: ResolvedFont) -> bool:
    if char in _SHX_SPECIALS:
        return False
    return ord(char) > 127 and resolved.bigfont_kind == "shx" and resolved.bigfont_path is not None


def _flush_ascii(
    text: str, height: float, width_factor: float, resolved: ResolvedFont
) -> Iterable[tuple[str, Any, float]]:
    if not text:
        return
    if resolved.primary_kind == "shx" and resolved.primary_path:
        cache = _shx_cache(resolved.primary_path)
        if cache is not None:
            from ezdxf.math import Matrix44
            from ezdxf.npshapes import to_matplotlib_path

            glyphs = []
            cursor = 0.0
            sy = _shx_scale(resolved.primary_path, height)
            sx = sy * width_factor
            for char in text:
                codes = _SHX_SPECIALS.get(char)
                if codes:
                    code = next((item for item in codes if item in cache.font.shapes), codes[0])
                else:
                    code = ord(char)
                if code > 32:
                    glyph = cache.get_shape(code)
                    matrix = Matrix44.scale(sx, sy, 1)
                    matrix[3, 0] = cursor
                    glyph.transform_inplace(matrix)
                    glyphs.append(glyph)
                cursor += cache.get_advance_width(code) * sx
            if glyphs:
                path = _shx_path_to_fill(to_matplotlib_path(glyphs), _shx_fill_pen(height))
                yield ("fill", path, cursor)
            elif cursor:
                yield ("fill", None, cursor)
            return
    yield _ttf_line(text, height, width_factor, resolved.primary_path or _fallback_ttf())


def _cjk_glyph(
    char: str, height: float, width_factor: float, resolved: ResolvedFont
) -> tuple[str, Any, float] | None:
    path = resolved.bigfont_path
    if not path:
        return _ttf_line(char, height, width_factor, _fallback_ttf())
    cache = _shx_cache(path)
    if cache is None:
        return _ttf_line(char, height, width_factor, _fallback_ttf())
    try:
        encoded = char.encode("gbk")
    except UnicodeEncodeError:
        return _ttf_line(char, height, width_factor, _fallback_ttf())
    if len(encoded) != 2:
        return _ttf_line(char, height, width_factor, _fallback_ttf())
    code = (encoded[0] << 8) | encoded[1]
    from ezdxf.math import Matrix44
    from ezdxf.npshapes import to_matplotlib_path

    sy = _shx_scale(path, height)
    sx = sy * width_factor
    glyph = cache.get_shape(code)
    glyph.transform_inplace(Matrix44.scale(sx, sy, 1))
    advance = cache.get_advance_width(code) * sx
    path = _shx_path_to_fill(to_matplotlib_path([glyph]), _shx_fill_pen(height))
    return ("fill", path, advance)


def _ttf_line(text: str, height: float, width_factor: float, fname: str | None) -> tuple[str, Any, float]:
    """Scale TTF so Latin cap / CJK ideograph body equals CAD ``height``."""

    if not text.strip():
        # matplotlib >= 3.10 的 TextPath 对纯空白字符串会抛
        # AttributeError: 'list' object has no attribute 'flags'；CAD 文本里
        # 会混入纯空格 run，这里返回空字形并保留近似前进量。
        from matplotlib.path import Path as _MplPath
        import numpy as _np

        empty = _MplPath(_np.zeros((2, 2)), [_MplPath.MOVETO, _MplPath.CLOSEPOLY])
        return ("fill", empty, len(text) * height * width_factor * 0.5)

    prop = font_manager.FontProperties(fname=fname, size=1.0) if fname else font_manager.FontProperties(size=1.0)
    path = TextPath((0.0, 0.0), text, size=1.0, prop=prop)
    extents = path.get_extents()
    letters = [char for char in text if not char.isspace()]
    cjk = bool(letters) and all(ord(char) > 127 and char not in _SHX_SPECIALS for char in letters)
    scale = world_per_font_unit(height, fname, kind="ttf", cjk=cjk)
    # Keep the baseline at y=0. width_factor is X only.
    transform = Affine2D().translate(-extents.x0, 0.0).scale(scale * width_factor, scale)
    fitted = path.transformed(transform)
    advance = extents.width * scale * width_factor
    return ("fill", fitted, advance)


def _ttf_cap_height(fname: str | None) -> float:
    """Uppercase cap height of a size=1 TextPath. CAD DXF 40 maps to this, not em."""

    return _ttf_cap_height_cached(fname or "")


def _ttf_ideograph_height(fname: str | None) -> float:
    return _ttf_ideograph_height_cached(fname or "")


@lru_cache(maxsize=32)
def _ttf_cap_height_cached(fname: str) -> float:
    prop = font_manager.FontProperties(fname=fname or None, size=1.0)
    path = TextPath((0.0, 0.0), "H", size=1.0, prop=prop)
    extents = path.get_extents()
    # Baseline is ~0; use top of H. Fall back to ink height if the font has no H.
    cap = max(float(extents.y1), float(extents.height))
    return cap if cap > 1e-9 else 1.0


@lru_cache(maxsize=32)
def _ttf_ideograph_height_cached(fname: str) -> float:
    prop = font_manager.FontProperties(fname=fname or None, size=1.0)
    path = TextPath((0.0, 0.0), "中", size=1.0, prop=prop)
    extents = path.get_extents()
    body = max(float(extents.height), float(extents.y1) - min(float(extents.y0), 0.0))
    return body if body > 1e-9 else _ttf_cap_height_cached(fname)


def _shx_scale(font_path: str, height: float) -> float:
    """``height / cap`` (Latin) or ``height / ideograph body`` (bigfont)."""

    return world_per_font_unit(height, font_path, kind="shx")


def _shx_cap_units(font_path: str) -> float:
    return _shx_line_units(font_path)


@lru_cache(maxsize=32)
def _shx_line_units(font_path: str) -> float:
    cache = _shx_cache(font_path)
    if cache is None:
        return 1.0
    from ezdxf.math import BoundingBox2d

    try:
        header = Path(font_path).read_bytes()[:24]
    except OSError:
        header = b""
    if header.startswith(b"AutoCAD-86 bigfont"):
        for char in ("中", "国", "工"):
            try:
                encoded = char.encode("gbk")
            except UnicodeEncodeError:
                continue
            if len(encoded) != 2:
                continue
            code = (encoded[0] << 8) | encoded[1]
            if code not in cache.font.shapes:
                continue
            verts = list(cache.get_shape(code).control_vertices())
            if len(verts) < 2:
                continue
            box = BoundingBox2d(verts[:-1])
            body = float(box.size.y)
            if body > 1e-9:
                return body
    for char in ("H", "A", "X"):
        code = ord(char)
        if code not in cache.font.shapes:
            continue
        verts = list(cache.get_shape(code).control_vertices())
        if len(verts) < 2:
            continue
        box = BoundingBox2d(verts[:-1])
        top = float(box.extmax.y)
        if top > 1e-9:
            return top
    official = float(
        getattr(cache.font_measurements, "cap_height", 0) or getattr(cache.font, "above", 0) or 0
    )
    return official if official > 1e-9 else 1.0


def _fallback_ttf() -> str | None:
    index = font_file_index()
    for name in ("SimHei.ttf", "simhei.ttf", "Simsun.ttc", "Songti.ttc", "PingFang.ttc"):
        if name.lower() in index:
            return index[name.lower()]
    for path in (
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ):
        if Path(path).is_file():
            return path
    return None


@lru_cache(maxsize=32)
def _shx_cache(path: str):
    data = Path(path).read_bytes()
    if data.startswith(b"AutoCAD-86 bigfont"):
        return _load_bigfont(path, data)
    try:
        from ezdxf.fonts.shapefile import GlyphCache, readfile

        return GlyphCache(readfile(path))
    except Exception:
        return None


def _load_bigfont(path: str, data: bytes):
    from ezdxf.fonts.shapefile import DataReader, GlyphCache, ShapeFile, Symbol, parse_shape_codes

    marker = data.find(b"\x1a")
    if marker < 0:
        return None
    index = marker + 1

    def u16(at: int) -> int:
        return data[at] + (data[at + 1] << 8)

    def u32(at: int) -> int:
        return int.from_bytes(data[at : at + 4], "little")

    _item_len = u16(index)
    count = u16(index + 2)
    nchange = u16(index + 4)
    cursor = index + 6 + nchange * 4
    shapes = {}
    above = 127
    for _ in range(count):
        code = u16(cursor)
        length = u16(cursor + 2)
        offset = u32(cursor + 4)
        cursor += 8
        if not (code or length or offset) or offset + length > len(data):
            continue
        blob = data[offset : offset + length]
        nul = blob.find(b"\x00")
        payload = blob[nul + 1 :] if nul >= 0 else blob
        if code == 0 and len(payload) >= 1:
            above = payload[0] or above
        try:
            codes = parse_shape_codes(DataReader(payload), unifont=False)
        except Exception:
            continue
        shapes[code] = Symbol(code, len(payload), b"", codes)
    if not shapes:
        return None
    font = ShapeFile(Path(path).stem.encode("ascii", "ignore") or b"big", above=above, below=0)
    font.shapes = shapes
    try:
        return GlyphCache(font)
    except Exception:
        return None
