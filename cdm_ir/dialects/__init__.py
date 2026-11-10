"""院内 / 软件方言包：高召回弱证据，不是国标。

设计院 logo 块名、图签块名、xref 轴层、某张图实测的门槛都是编码。
按 ``ProjectProfile.dialect_id``（workspace.json）选包；``RunContext`` 与
``load_project_profile`` 已接线 ``apply_dialect_id``。缺省是国标空包
（无院标/图签/排除集，标定数字为 ``None``）。``boxia`` 只在 ``REGISTRY``，
必须显式 ``dialect_id`` 才生效。

换院必须换包或 ``set_dialect_pack``；禁止把这些名字抄回提取器冒充国标。
国标语法（点划=轴、平法注写、YOLO 主体/图签类名）不在本包。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

__all__ = [
    "DEFAULT_DIALECT",
    "DEFAULT_DIALECT_ID",
    "DialectPack",
    "REGISTRY",
    "apply_dialect_id",
    "get_dialect_pack",
    "resolve_dialect_pack",
    "set_dialect_pack",
    "using_dialect_pack",
]


@dataclass(frozen=True)
class DialectPack:
    """One institute/software dialect. Values are encodings, not rules."""

    dialect_id: str
    logo_block_names: frozenset[str]
    title_frame_blocks: frozenset[str]
    plan_line_exclude_tokens: tuple[str, ...]
    axis_xref_layers: tuple[str, ...]
    # Per-dialect calibrations, not GB thresholds. None = unused.
    centerish_gate: int | None
    schedule_row_cap: int | None
    # Optional coverage-note hints (entity / _ArchTick counts). None = no special case.
    doc_entity_count: int | None = None
    doc_archtick_inserts: int | None = None

    @property
    def title_owners(self) -> frozenset[str]:
        return self.logo_block_names | self.title_frame_blocks


# Pure national-standard pack: no institute furniture, no measured caps.
NEUTRAL = DialectPack(
    dialect_id="gb",
    logo_block_names=frozenset(),
    title_frame_blocks=frozenset(),
    plan_line_exclude_tokens=(),
    axis_xref_layers=(),
    centerish_gate=None,
    schedule_row_cap=None,
)

# Example dialect data: 博厦 / Y-7 furniture, xref axis layer, and two measured caps.
# Not a national-standard list. Another office needs its own pack.
BOXIA = DialectPack(
    dialect_id="boxia",
    logo_block_names=frozenset(
        {"博厦logo", "博厦英文全称", "广州博厦中文名", "公司logo"}
    ),
    title_frame_blocks=frozenset({"BX-TK", "T7", "SX-T6-TQ"}),
    plan_line_exclude_tokens=("博厦",),
    axis_xref_layers=("S-Y7-WBS$0$CENTER",),
    # Y-7-architecture presenter LINE count that lint treats as the centerish gate.
    centerish_gate=3070,
    # Y-7 column schedule bound: 4 marks × 2 elevation segments.
    schedule_row_cap=8,
    # Example-drawing coverage notes; another office leaves these None.
    doc_entity_count=17286,
    doc_archtick_inserts=759,
)

DEFAULT_DIALECT_ID = NEUTRAL.dialect_id
DEFAULT_DIALECT = NEUTRAL
REGISTRY: dict[str, DialectPack] = {
    NEUTRAL.dialect_id: NEUTRAL,
    BOXIA.dialect_id: BOXIA,
}

_override: DialectPack | None = None


def get_dialect_pack() -> DialectPack:
    """Active pack. ``set_dialect_pack`` overrides; otherwise ``DEFAULT_DIALECT``."""

    return _override if _override is not None else DEFAULT_DIALECT


def set_dialect_pack(pack: DialectPack | None) -> None:
    """Process-wide override. ``None`` restores ``DEFAULT_DIALECT``."""

    global _override
    _override = pack


def resolve_dialect_pack(dialect_id: str | None) -> DialectPack:
    """Map ``ProjectProfile.dialect_id`` to a pack. ``None`` / empty → default."""

    key = str(dialect_id or "").strip()
    if not key:
        return DEFAULT_DIALECT
    try:
        return REGISTRY[key]
    except KeyError as exc:
        known = ", ".join(sorted(REGISTRY))
        raise KeyError(f"unknown dialect_id {key!r}; known: {known}") from exc


def apply_dialect_id(dialect_id: str | None) -> DialectPack:
    """Resolve ``dialect_id`` and install it as the process-wide pack."""

    if not str(dialect_id or "").strip():
        set_dialect_pack(None)
        return DEFAULT_DIALECT
    pack = resolve_dialect_pack(dialect_id)
    set_dialect_pack(pack)
    return pack


@contextmanager
def using_dialect_pack(pack: DialectPack | None) -> Iterator[DialectPack]:
    """Temporarily install ``pack`` (``None`` = default). Restores the prior override."""

    previous = _override
    set_dialect_pack(pack)
    try:
        yield get_dialect_pack()
    finally:
        set_dialect_pack(previous)
