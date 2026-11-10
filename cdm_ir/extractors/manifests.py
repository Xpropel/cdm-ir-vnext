"""ExtractorManifest schema and adapters for wave-2 package shapes.

专业实现自己提供 ``MANIFEST`` / ``EXTRACTOR_IDS``；本模块只规范化字段，
不抄一份函数指针。机电不在此登记新身份。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


KNOWN_LAYER_KEYS = frozenset(
    {
        "contracts",
        "artifacts",
        "source_libredwg",
        "source_objectarx",
        "source_registry",
        "documents",
        "sheet_packages",
        "presenter_view",
        "evidence_index",
        "knowledge",
        "spatial_observations",
        "assertions",
        "assertion_resolution",
        "building_model",
        "geometry",
        "context",
        "indexes",
        "store",
        "components",
        "adjudication",
        "cad_ir",
        "dwg",
        "libre",
        "objectarx",
        "raw_libredwg",
        "vertical_system",
        "index_crossref",
        "legend",
        "assembly_index",
        "solid_objects",
        "title_block_ladder",
        "sheet_regions",
        "line_buckets",
        "block_census",
    }
)

#: 显式 id 表，禁止 pkgutil 扫目录（机电空壳不得混入）。
COMMON_ALREADY_UNIT_IDS = (
    "title_block_extractor",
    "axis_extractor",
    "table_extractor",
    "region_extractor",
    "annotation_extractor",
    "dimension_extractor",
    "line_bucket_extractor",
    "block_census_extractor",
    "llm_adjudication",
)
COMMON_EMBEDDED_IDS = (
    "index_bubble",
    "index_crossref",
    "legend",
    "storey_height",
    "level_elevation",
    "vertical_system",
)
COMMON_CLASSIFIER_IDS = ("paper_symbol",)
STRUCTURE_IDENTITY_EXTRACTOR_IDS = (
    "slab_extractor",
    "beam_extractor",
    "column_extractor",
    "structure_wall_band_extractor",
    "structure_schedule_row_extractor",
)
STRUCTURE_SPECIALIST_EXTRACTOR_IDS = (
    "structure_general_rules",
    "structure_scope_binding",
    "structure_reinforcement_extractor",
    "structure_concrete_durability_extractor",
    "structure_foundation_extractor",
    "structure_detail_opening_extractor",
    "structure_load_seismic_extractor",
    "structure_steel_industrial_extractor",
)
STRUCTURE_EXTRACTOR_IDS = (
    STRUCTURE_IDENTITY_EXTRACTOR_IDS + STRUCTURE_SPECIALIST_EXTRACTOR_IDS
)
ARCHITECTURE_EXTRACTOR_IDS = (
    "wall_leaf_extractor",
    "door_extractor",
    "window_extractor",
    "opening_symbol_extractor",
    "area_note_extractor",
    "door_window_schedule_extractor",
)
IDENTITY_EXTRACTOR_IDS = (
    STRUCTURE_IDENTITY_EXTRACTOR_IDS + ARCHITECTURE_EXTRACTOR_IDS
)
EMBEDDED_PIPELINE_IDS = COMMON_EMBEDDED_IDS + IDENTITY_EXTRACTOR_IDS

CANDIDATE_KIND_TO_EXTRACTOR = {
    "slab": "slab_extractor",
    "beam": "beam_extractor",
    "column": "column_extractor",
    "wall_band": "structure_wall_band_extractor",
    "door": "door_extractor",
    "window": "window_extractor",
    "quarter_swing": "opening_symbol_extractor",
    "window_sash": "opening_symbol_extractor",
    "wall_leaf": "wall_leaf_extractor",
    "area_note": "area_note_extractor",
    "schedule_row": "door_window_schedule_extractor",
    "index_bubble": "index_bubble",
}

EXTRACTOR_OVERLAY_ROLES = {
    "slab_extractor": frozenset({"slab"}),
    "beam_extractor": frozenset({"beam"}),
    "column_extractor": frozenset({"column"}),
    "structure_wall_band_extractor": frozenset({"wall_band"}),
    "door_extractor": frozenset({"door"}),
    "window_extractor": frozenset({"window"}),
    "opening_symbol_extractor": frozenset({"quarter_swing", "window_sash"}),
    "area_note_extractor": frozenset({"area_note"}),
    "door_window_schedule_extractor": frozenset({"schedule_row"}),
    "wall_leaf_extractor": frozenset({"wall_leaf"}),
    "index_bubble": frozenset({"index_bubble"}),
}

IDENTITY_OVERLAY_IDS = tuple(
    eid
    for eid, roles in EXTRACTOR_OVERLAY_ROLES.items()
    if eid != "structure_wall_band_extractor"
) + ("structure_wall_band_extractor",)


@dataclass(frozen=True, slots=True)
class ExtractorManifest:
    id: str
    title: str
    discipline: str
    grammar_layer: str
    depends_on: tuple[str, ...]
    consumes: tuple[str, ...]
    emits: tuple[str, ...]
    code_paths: tuple[str, ...]
    overlay: str | None
    in_default_pipeline: bool
    frozen_if_discipline: tuple[str, ...]
    status: str
    entry: str
    grammar_layers: tuple[str, ...] = ()
    emits_artifact: str = ""
    description: str = ""
    consumes_edge_types: tuple[str, ...] = ()
    consumes_status_literals: tuple[str, ...] = ()
    emits_status_literals: tuple[str, ...] = ()

    @property
    def embedded(self) -> bool:
        return self.status in {"embedded", "classifier"}


COMMON_PIPELINE_MANIFESTS: tuple[dict[str, Any], ...] = (
    {
        "id": "title_block_extractor",
        "title": "图签提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_sheet_packages",),
        "consumes": ("documents", "sheet_packages", "source_libredwg"),
        "emits": ("title_block_ladder",),
        "code_paths": (
            "documents/title_block_ladder.py",
            "llm/title_block.py",
        ),
        "overlay": None,
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "apply_ladder_to_documents",
        "description": "图号/图名/比例证据阶梯；只填空字段。",
    },
    {
        "id": "axis_extractor",
        "title": "轴网提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "presenter_view"),
        "consumes": ("documents", "cad_ir", "presenter_view"),
        "emits": ("axis_extractor",),
        "code_paths": ("spatial/axis_extractor.py",),
        "overlay": "axis_overlay_items",
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_axis_extraction",
        "description": "单页轴线多级阶梯与跨页开间对账并列。",
    },
    {
        "id": "table_extractor",
        "title": "表格提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "L2_sheet_packages", "axis_extractor"),
        "consumes": (
            "documents",
            "sheet_packages",
            "source_libredwg",
            "axis_extractor",
        ),
        "emits": ("table_extractor",),
        "code_paths": ("spatial/table_extractor.py",),
        "overlay": "table_overlay_items",
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_table_extraction",
        "description": "证成格子表与附注栏后发布略大矩形。",
    },
    {
        "id": "region_extractor",
        "title": "区域提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": (
            "L2_document_graph",
            "L2_sheet_packages",
            "presenter_view",
        ),
        "consumes": (
            "documents",
            "sheet_packages",
            "source_libredwg",
        ),
        "emits": ("sheet_regions",),
        "code_paths": (
            "spatial/sheet_regions/builder.py",
            "spatial/sheet_regions/yolo.py",
            "runtime/drawing_gate/__init__.py",
            "runtime/drawing_gate/protocol.py",
            "runtime/drawing_gate/coord.py",
            "runtime/drawing_gate/resolve.py",
            "runtime/drawing_gate/worker.py",
            "runtime/drawing_gate/client.py",
            "runtime/drawing_gate/scheme.json",
        ),
        "overlay": "region_overlay_items",
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_sheet_regions",
        "description": "YOLO 闸门：临摹 PNG 检出主体/表格/说明/图签/详图。",
    },
    {
        "id": "annotation_extractor",
        "title": "标注提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "presenter_view"),
        "consumes": ("documents", "presenter_view"),
        "emits": ("annotation_extractor",),
        "code_paths": ("spatial/annotation_extractor.py",),
        "overlay": "annotation_overlay_items",
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_annotation_extraction",
        "description": "字 + 指示路径极性装配，不绑宿主、不解析平法。数据源 PresenterView。",
        "consumes_edge_types": ("mark_to_member",),
        "emits_status_literals": ("paired", "unbound", "awaiting_opening_symbol"),
    },
    {
        "id": "dimension_extractor",
        "title": "尺寸提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "presenter_view"),
        "consumes": ("documents", "cad_ir", "source_libredwg", "presenter_view"),
        "emits": ("dimension_extractor",),
        "code_paths": ("spatial/dimension_extractor.py",),
        "overlay": "dimension_overlay_items",
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_dimension_extraction",
        "description": "原生 DIMENSION 自证优先，TCH 展成区间，炸开保底。",
    },
    {
        "id": "line_bucket_extractor",
        "title": "线种提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "region_extractor"),
        "consumes": ("documents", "cad_ir", "sheet_regions"),
        "emits": ("line_buckets",),
        "code_paths": ("spatial/line_buckets.py",),
        "overlay": None,
        "in_default_pipeline": False,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_line_buckets",
        "description": "view lines 按落点分桶。默认不进全量管线。",
    },
    {
        "id": "block_census_extractor",
        "title": "块普查提取器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": ("L2_document_graph", "region_extractor"),
        "consumes": ("documents", "cad_ir", "sheet_regions"),
        "emits": ("block_census",),
        "code_paths": ("observations/block_identity.py",),
        "overlay": None,
        "in_default_pipeline": False,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_project_block_census",
        "description": "图例命名 + 平面 ≥2 次同构才 resolved。",
    },
    {
        "id": "paper_symbol",
        "title": "纸面圈角色分类器",
        "discipline": "common",
        "grammar_layer": "gb_linework",
        "depends_on": (),
        "consumes": (),
        "emits": ("paper_symbol",),
        "code_paths": ("primitives/paper_symbol.py",),
        "overlay": None,
        "in_default_pipeline": False,
        "frozen_if_discipline": (),
        "status": "classifier",
        "entry": "paper_circle_role",
        "description": "纸面直径 + 是否在轴端延长线；不是独立跑批。",
    },
    {
        "id": "llm_adjudication",
        "title": "LLM 闭集裁决",
        "discipline": "common",
        "grammar_layer": "pingfa",
        "depends_on": (
            "L3_L4_spatial_observations",
            "reading_knowledge",
            "column_extractor",
            "beam_extractor",
            "slab_extractor",
            "table_extractor",
            "index_bubble",
            "dimension_extractor",
        ),
        "consumes": (
            "spatial_observations",
            "knowledge",
            "documents",
            "presenter_view",
            "column_extractor",
            "beam_extractor",
            "slab_extractor",
            "table_extractor",
            "index_bubble",
            "dimension_extractor",
        ),
        "emits": ("adjudication",),
        "code_paths": (
            "adjudication/unit.py",
            "adjudication/cases.py",
            "adjudication/runner.py",
            "adjudication/applicator.py",
            "adjudication/fingerprint.py",
        ),
        "overlay": None,
        "in_default_pipeline": True,
        "frozen_if_discipline": (),
        "status": "already_unit",
        "entry": "run_llm_adjudication",
        "description": "身份投影后、L5 前：生成闭集案件；--without-llm 只出案。",
        "consumes_edge_types": ("kz_assign", "cross_page_same_mark"),
    },
)


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return tuple(str(item) for item in value if str(item))
    return (str(value),)


def _as_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return bool(value)


def normalize_manifest(raw: Mapping[str, Any] | ExtractorManifest) -> ExtractorManifest:
    """把结构 ``EXTRACTOR_IDS`` 侧 dict 与建筑 ``MANIFEST`` dict 收成同一形状。"""

    if isinstance(raw, ExtractorManifest):
        return raw
    grammar_layers = _as_tuple(raw.get("grammar_layers"))
    grammar_layer = str(raw.get("grammar_layer") or "")
    if not grammar_layer and grammar_layers:
        grammar_layer = grammar_layers[0]
    status = str(raw.get("status") or "embedded")
    in_default = _as_bool(raw.get("in_default_pipeline"), default=False)
    if status in {"embedded", "classifier"}:
        in_default = False
    overlay = raw.get("overlay")
    if overlay == "candidates":
        overlay_name = "candidates"
    else:
        overlay_name = _as_optional_str(overlay)
    emits = _as_tuple(raw.get("emits"))
    artifact = str(raw.get("emits_artifact") or "")
    if not emits and artifact.startswith("candidate_kind="):
        emits = (artifact.split("=", 1)[1],)
    consumes_edge_types = _as_tuple(raw.get("consumes_edge_types"))
    _validate_consumes_edge_types(consumes_edge_types)
    consumes_status_literals = _as_tuple(raw.get("consumes_status_literals"))
    emits_status_literals = _as_tuple(raw.get("emits_status_literals"))
    return ExtractorManifest(
        id=str(raw["id"]),
        title=str(raw.get("title") or raw["id"]),
        discipline=str(raw.get("discipline") or "common"),
        grammar_layer=grammar_layer or "gb_linework",
        depends_on=_as_tuple(raw.get("depends_on")),
        consumes=_as_tuple(raw.get("consumes")),
        emits=emits,
        code_paths=_as_tuple(raw.get("code_paths")),
        overlay=overlay_name,
        in_default_pipeline=in_default,
        frozen_if_discipline=_as_tuple(raw.get("frozen_if_discipline")),
        status=status,
        entry=str(raw.get("entry") or ""),
        grammar_layers=grammar_layers,
        emits_artifact=artifact,
        description=str(raw.get("description") or raw.get("title") or ""),
        consumes_edge_types=consumes_edge_types,
        consumes_status_literals=consumes_status_literals,
        emits_status_literals=emits_status_literals,
    )


def _validate_consumes_edge_types(values: Sequence[str]) -> None:
    from cdm_ir.assembly.view import EDGE_TYPES

    unknown = [item for item in values if item not in EDGE_TYPES]
    if unknown:
        raise ValueError(
            "consumes_edge_types 不在 edge_type 闭集: " + ", ".join(unknown)
        )


def unknown_consumes(
    manifest: ExtractorManifest,
    *,
    known_extractor_ids: Sequence[str] = (),
    extra_layers: Sequence[str] = (),
) -> tuple[str, ...]:
    """``consumes`` 既不是提取器 id 也不是已发布 layer key 时列出。"""

    known = set(KNOWN_LAYER_KEYS)
    known.update(known_extractor_ids)
    known.update(extra_layers)
    unknown = [item for item in manifest.consumes if item not in known]
    return tuple(unknown)


def pipeline_code_paths(paths: Sequence[str]) -> tuple[str, ...]:
    """Manifest code_paths → ``pipeline.units`` 相对 ``cdm_ir/`` 的路径。"""

    out: list[str] = []
    for raw in paths:
        text = str(raw).replace("\\", "/")
        if text.startswith("cdm_ir/"):
            text = text[len("cdm_ir/") :]
        elif text.startswith("cdm_ir."):
            text = text[len("cdm_ir.") :].replace(".", "/")
            if not text.endswith(".py"):
                text = f"{text}.py"
        out.append(text)
    return tuple(out) or ("extractors/registry.py",)
