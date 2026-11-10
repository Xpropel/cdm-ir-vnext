"""专业登记：文件名/图名分流，以及各专业候选入口。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ALL_DISCIPLINES = (
    "architecture",
    "structure",
    "electrical",
    "hvac",
    "plumbing",
)
#: 机电三专业先冻住：规则包保留，管线默认不跑身份。
FROZEN_DISCIPLINES = ("electrical", "hvac", "plumbing")
ACTIVE_DISCIPLINES = ("architecture", "structure")
DEFAULT_DISCIPLINES = ("structure",)

ALIASES = {
    "architecture": "architecture",
    "arch": "architecture",
    "a": "architecture",
    "建筑": "architecture",
    "建施": "architecture",
    "structure": "structure",
    "struct": "structure",
    "s": "structure",
    "结构": "structure",
    "结施": "structure",
    "electrical": "electrical",
    "electric": "electrical",
    "e": "electrical",
    "dq": "electrical",
    "dqy": "electrical",
    "电气": "electrical",
    "电施": "electrical",
    "hvac": "hvac",
    "m": "hvac",
    "暖通": "hvac",
    "暖施": "hvac",
    "空调": "hvac",
    "plumbing": "plumbing",
    "p": "plumbing",
    "给排水": "plumbing",
    "水施": "plumbing",
    "给水": "plumbing",
    "排水": "plumbing",
    "all": "*",
    "*": "*",
    "全部": "*",
}

_TITLE_TOKENS: Mapping[str, tuple[str, ...]] = {
    "architecture": ("建施", "建筑专业", "建筑平面", "建筑立面", "建筑剖面", "门窗表", "墙身详图"),
    "structure": ("结施", "结构专业", "配筋图", "平法", "承台", "桩基", "柱配筋", "梁配筋", "板配筋"),
    "electrical": ("电施", "电气专业", "照明平面", "动力平面", "弱电", "防雷", "配电系统"),
    "hvac": ("暖施", "暖通专业", "空调平面", "通风平面", "防排烟", "空调机房"),
    "plumbing": (
        "水施",
        "给排水专业",
        "给水平面",
        "排水平面",
        "消火栓",
        "消防给水",
        "喷淋平面",
    ),
}

_FILE_TOKENS: Mapping[str, tuple[str, ...]] = {
    "architecture": ("建筑", "建施", "architecture"),
    "structure": ("结构", "结施", "structure"),
    "electrical": ("电气", "电施", "dqy", "dq-"),
    "hvac": ("暖通", "暖施", "空调"),
    "plumbing": ("给排水", "水施", "给水", "排水"),
}


@dataclass(frozen=True)
class DisciplineSpec:
    id: str
    title: str
    drawing_prefix: str
    package: str
    code_rules: tuple[str, ...]
    review_card: str
    sample_drawing: Path | None = None


def specs() -> tuple[DisciplineSpec, ...]:
    return (
        DisciplineSpec(
            "architecture",
            "建筑",
            "建施",
            "cdm_ir.disciplines.architecture",
            ("door_window_mark", "wall_leaf"),
            "cdm_ir/disciplines/architecture/knowledge_cards/出版审查.md",
        ),
        DisciplineSpec(
            "structure",
            "结构",
            "结施",
            "cdm_ir.disciplines.structure",
            (
                "slab_identity",
                "annotation_polarity",
                "legend_variants",
                "line_kind",
                "paper_symbol",
            ),
            "cdm_ir/disciplines/structure/knowledge_cards/出版审查.md",
        ),
        DisciplineSpec(
            "electrical",
            "电气",
            "电施",
            "cdm_ir.disciplines.electrical",
            ("circuit_symbol",),
            "cdm_ir/disciplines/electrical/knowledge_cards/出版审查.md",
        ),
        DisciplineSpec(
            "hvac",
            "暖通",
            "暖施",
            "cdm_ir.disciplines.hvac",
            ("duct_run",),
            "cdm_ir/disciplines/hvac/knowledge_cards/出版审查.md",
        ),
        DisciplineSpec(
            "plumbing",
            "给排水",
            "水施",
            "cdm_ir.disciplines.plumbing",
            ("pipe_run",),
            "cdm_ir/disciplines/plumbing/knowledge_cards/出版审查.md",
        ),
    )


def get_discipline(discipline_id: str) -> DisciplineSpec:
    normalized = normalize_disciplines((discipline_id,))
    if len(normalized) != 1:
        raise KeyError(discipline_id)
    for spec in specs():
        if spec.id == normalized[0]:
            return spec
    raise KeyError(discipline_id)


def normalize_disciplines(values: Sequence[str] | None) -> tuple[str, ...]:
    if not values:
        return DEFAULT_DISCIPLINES
    resolved: list[str] = []
    for raw in values:
        key = str(raw or "").strip().lower()
        mapped = ALIASES.get(key) or ALIASES.get(str(raw or "").strip())
        if mapped is None:
            raise ValueError(f"未知专业：{raw}")
        if mapped == "*":
            return ACTIVE_DISCIPLINES
        if mapped not in resolved:
            resolved.append(mapped)
    return tuple(resolved) or DEFAULT_DISCIPLINES


def is_frozen_discipline(discipline: str | None) -> bool:
    """电气 / 暖通 / 给排水：登记还在，管线不跑身份。"""

    raw = str(discipline or "").strip()
    if not raw:
        return False
    mapped = ALIASES.get(raw.lower()) or ALIASES.get(raw)
    if mapped == "*":
        return False
    return (mapped or raw.lower()) in FROZEN_DISCIPLINES


def active_disciplines(values: Sequence[str] | None) -> tuple[str, ...]:
    """管线实际要跑的专业。``None`` 仍是默认结构；显式机电可以滤成空。"""

    if values is None:
        return DEFAULT_DISCIPLINES
    return tuple(
        item for item in normalize_disciplines(values) if not is_frozen_discipline(item)
    )


def classify_text(text: str) -> str | None:
    raw = str(text or "")
    compact = raw.replace(" ", "").upper()
    hits = [
        discipline
        for discipline, tokens in _TITLE_TOKENS.items()
        if any(token.upper() in compact for token in tokens)
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def classify_artifact(path: str | Path) -> str | None:
    name = Path(path).name.replace(" ", "").lower()
    hits = [
        discipline
        for discipline, tokens in _FILE_TOKENS.items()
        if any(token.lower() in name for token in tokens)
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def classify_sheet(
    title: str,
    *,
    artifact_path: str | Path | None = None,
) -> str | None:
    by_title = classify_text(title)
    if by_title:
        return by_title
    if artifact_path is not None:
        return classify_artifact(artifact_path)
    return None


def collect_candidates(
    discipline: str,
    **payload: Any,
) -> list[dict[str, Any]]:
    if is_frozen_discipline(discipline):
        return []
    collector = _collector(discipline)
    if collector is None:
        return []
    return list(collector(**payload) or [])


def _collector(discipline: str) -> Callable[..., Sequence[Mapping[str, Any]]] | None:
    if discipline == "architecture":
        from cdm_ir.disciplines.architecture.candidates import collect_candidates as collect
    elif discipline == "electrical":
        from cdm_ir.disciplines.electrical.candidates import collect_candidates as collect
    elif discipline == "hvac":
        from cdm_ir.disciplines.hvac.candidates import collect_candidates as collect
    elif discipline == "plumbing":
        from cdm_ir.disciplines.plumbing.candidates import collect_candidates as collect
    elif discipline == "structure":
        from cdm_ir.disciplines.structure.candidates import collect_candidates as collect
    else:
        return None
    return collect
