"""Runnable pipeline units and the human-facing component inventory.

``framework/catalog.py`` is the hierarchical module map (every file/package).
This module is the *execution* graph.  Full build, combined run, and single
run all compose the same units.  Fingerprints hash only the unit's own code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class PipelineUnit:
    id: str
    title: str
    group: str
    depends_on: tuple[str, ...]
    invalidates: tuple[str, ...]
    code_paths: tuple[str, ...]
    input_keys: tuple[str, ...]
    output_keys: tuple[str, ...]
    param_keys: tuple[str, ...]
    in_default_pipeline: bool
    hash_pipeline_code: bool
    description: str


@dataclass(frozen=True, slots=True)
class Component:
    id: str
    title: str
    kind: str
    runnable: str | None
    path: str
    description: str


# Units that read drawing notes and notes-page tables as laid out on the sheet go through note_layout;
# fingerprints hash only declared code, so they list note_layout and what it loads.
_NOTE_READING_PATHS = (
    "disciplines/structure/extractors/note_layout.py",
    "spatial/text_layout.py",
    "disciplines/structure/extractors/readers/entities.py",
    "disciplines/structure/extractors/readers/subviews.py",
    "capabilities/sheet_entities.py",
)


def _unit_from_manifest(manifest: object) -> PipelineUnit:
    """从 ExtractorManifest 生成执行单元。embedded 不进默认全量链，以免改 --from。"""

    from cdm_ir.extractors.manifests import ExtractorManifest, pipeline_code_paths

    if not isinstance(manifest, ExtractorManifest):
        raise TypeError(f"expected ExtractorManifest, got {type(manifest)!r}")
    code_paths = pipeline_code_paths(manifest.code_paths)
    return PipelineUnit(
        id=manifest.id,
        title=manifest.title,
        group="extractor",
        depends_on=(),
        invalidates=(),
        code_paths=code_paths,
        input_keys=("spatial_observations",),
        output_keys=(manifest.id,),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description=manifest.description or manifest.title,
    )


def _embedded_extractor_units() -> list[PipelineUnit]:
    from cdm_ir.extractors.registry import embedded_pipeline_manifests

    return [_unit_from_manifest(item) for item in embedded_pipeline_manifests()]


def _structure_specialist_units() -> list[PipelineUnit]:
    """Standalone document projections; never identity/default pipeline units."""

    from cdm_ir.extractors.manifests import (
        STRUCTURE_SPECIALIST_EXTRACTOR_IDS,
        pipeline_code_paths,
    )
    from cdm_ir.extractors.registry import get_manifest

    units: list[PipelineUnit] = []
    bridge = "disciplines/structure/extractors/specialist_projection.py"
    for extractor_id in STRUCTURE_SPECIALIST_EXTRACTOR_IDS:
        manifest = get_manifest(extractor_id)
        paths = tuple(dict.fromkeys((bridge, *_NOTE_READING_PATHS, *pipeline_code_paths(manifest.code_paths))))
        units.append(
            PipelineUnit(
                id=extractor_id,
                title=manifest.title,
                group="specialist_extractor",
                depends_on=("L2_document_graph", "presenter_view"),
                invalidates=(),
                code_paths=paths,
                input_keys=("documents", "presenter_view"),
                output_keys=("components",),
                param_keys=(),
                in_default_pipeline=False,
                hash_pipeline_code=False,
                description=(
                    manifest.description
                    or f"{manifest.title}；只写候选与 partial coverage。"
                ),
            )
        )
    return units


# -- default L0–L8 chain (ids must match build_project / build-state) ------

_DEFAULT: list[PipelineUnit] = [
    PipelineUnit(
        id="semantic_contract",
        title="语义契约",
        group="stage",
        depends_on=(),
        invalidates=(),
        code_paths=("contracts",),
        input_keys=(),
        output_keys=("contracts",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="写出 9 层对象类型与状态域的机器可读契约。",
    ),
    PipelineUnit(
        id="L0_artifacts",
        title="L0 原始制品",
        group="stage",
        depends_on=(),
        invalidates=(),
        code_paths=("artifacts",),
        input_keys=("dwg", "libre", "objectarx"),
        output_keys=("artifacts",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="登记 DWG 身份与双解析器原始输出目录。",
    ),
    PipelineUnit(
        id="L1_libredwg_facts",
        title="L1 LibreDWG 事实",
        group="stage",
        depends_on=("L0_artifacts",),
        invalidates=(),
        code_paths=("source",),
        input_keys=("libre", "dwg"),
        output_keys=("source_libredwg",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="开源解析器类型化记录。",
    ),
    PipelineUnit(
        id="L1_objectarx_facts",
        title="L1 ObjectARX 事实",
        group="stage",
        depends_on=("L0_artifacts",),
        invalidates=(),
        code_paths=("source",),
        input_keys=("objectarx", "dwg"),
        output_keys=("source_objectarx",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="官方运行时类型化记录，与 Libre 并行保留。",
    ),
    PipelineUnit(
        id="L1_source_registry",
        title="L1 来源登记",
        group="stage",
        depends_on=("L1_libredwg_facts", "L1_objectarx_facts"),
        invalidates=(),
        code_paths=("source",),
        input_keys=("source_libredwg", "source_objectarx"),
        output_keys=("source_registry",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="统一身份、语义哈希与 same_handle 对账。",
    ),
    PipelineUnit(
        id="L2_document_graph",
        title="L2 文档图谱",
        group="stage",
        depends_on=("L1_libredwg_facts",),
        invalidates=(),
        code_paths=("documents", "llm", "core"),
        input_keys=("source_libredwg", "cad_ir", "raw_libredwg"),
        output_keys=("documents",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="目录、图框、Sheet/View、表格与标注。",
    ),
    PipelineUnit(
        id="L2_sheet_packages",
        title="L2 单页切分",
        group="stage",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=("documents/partition.py", "documents/frames.py"),
        input_keys=("documents", "cad_ir", "source_libredwg", "raw_libredwg"),
        output_keys=("sheet_packages",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="按图框切出 sheet-packages，不再内嵌图签。",
    ),
    PipelineUnit(
        id="title_block_extractor",
        title="图签提取器",
        group="extractor",
        depends_on=("L2_sheet_packages",),
        invalidates=(),
        code_paths=("documents/title_block_ladder.py", "llm/title_block.py"),
        input_keys=("documents", "sheet_packages", "source_libredwg"),
        output_keys=("title_block_ladder",),
        param_keys=("use_llm",),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="图号/图名/比例证据阶梯；只填空字段。",
    ),
    PipelineUnit(
        id="presenter_view",
        title="证据访问层",
        group="stage",
        depends_on=("L2_sheet_packages",),
        invalidates=(),
        code_paths=(
            "evidence/presenter_view.py",
            "evidence/linetype_resolve.py",
            "evidence/bulge_normalize.py",
        ),
        input_keys=("cad_ir", "source_libredwg", "sheet_packages", "documents"),
        output_keys=("presenter_view",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="Join raw+CAD-IR+切页名单为 PresenterView；底图与提取器的唯一只读视口。",
    ),
    PipelineUnit(
        id="L2_evidence_index",
        title="L2 图页证据",
        group="stage",
        depends_on=("L2_document_graph", "title_block_extractor"),
        invalidates=(),
        code_paths=("evidence",),
        input_keys=("source_libredwg", "documents", "cad_ir", "raw_libredwg"),
        output_keys=("evidence_index",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="按 Sheet/View 收源记录与关键文字。",
    ),
    PipelineUnit(
        id="axis_extractor",
        title="轴网提取器",
        group="extractor",
        depends_on=("L2_document_graph", "presenter_view"),
        invalidates=("L3_L4_spatial_observations",),
        code_paths=(
            "spatial/axis_extractor.py",
            "spatial/axis_geometry.py",
            "spatial/axis_labels.py",
            "spatial/axis_consensus.py",
            "spatial/axis_merge.py",
            "spatial/axis_dimension.py",
            "spatial/grids.py",
            "documents/contexts.py",
            "core/io.py",
            "core/facts.py",
            "core/revision.py",
        ),
        input_keys=("documents", "cad_ir"),
        output_keys=("axis_extractor",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="单页轴线多级阶梯与跨页开间对账并列；尺寸包作第二路旁证，不回填轴位。",
    ),
    PipelineUnit(
        id="table_extractor",
        title="表格提取器",
        group="extractor",
        depends_on=(
            "L2_document_graph",
            "L2_sheet_packages",
            "axis_extractor",
            "presenter_view",
        ),
        invalidates=(),
        code_paths=(
            "spatial/table_extractor.py",
            "spatial/table_lattice.py",
            *_NOTE_READING_PATHS,
            "spatial/exclusion.py",
            "spatial/sheet_regions/axis_main.py",
            "spatial/sheet_regions/geometry.py",
            "core/io.py",
            "core/revision.py",
        ),
        input_keys=("documents", "sheet_packages", "source_libredwg", "axis_extractor", "presenter_view"),
        output_keys=("table_extractor",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="证成格子表与附注栏（等长横格，或无格时的左齐条列长句）后发布略大矩形；后续整块减去。不解析表义，不替代 L2 表窗或 reading.schedules。",
    ),
    PipelineUnit(
        id="region_extractor",
        title="区域提取器",
        group="extractor",
        depends_on=("L2_document_graph", "L2_sheet_packages", "presenter_view"),
        invalidates=(),
        code_paths=(
            "spatial/sheet_regions/builder.py",
            "spatial/sheet_regions/yolo.py",
            "spatial/sheet_regions/yolo_scheme.json",
            "spatial/sheet_regions/geometry.py",
            "spatial/sheet_regions/preview.py",
            "runtime/drawing_gate/__init__.py",
            "runtime/drawing_gate/protocol.py",
            "runtime/drawing_gate/coord.py",
            "runtime/drawing_gate/resolve.py",
            "runtime/drawing_gate/worker.py",
            "runtime/drawing_gate/client.py",
            "runtime/drawing_gate/scheme.json",
            "core/io.py",
        ),
        input_keys=(
            "documents",
            "sheet_packages",
            "source_libredwg",
        ),
        output_keys=("sheet_regions",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="YOLO 闸门：临摹 PNG 检出主体/表格/说明/图签/详图，落到纸面毫米。imgsz=1260、conf=0.8。不赋身份、不就近绑字。",
    ),
    PipelineUnit(
        id="annotation_extractor",
        title="标注提取器",
        group="extractor",
        depends_on=("L2_document_graph", "presenter_view"),
        invalidates=("L3_L4_spatial_observations",),
        code_paths=(
            "spatial/annotation_extractor.py",
            "spatial/annotation_host_link.py",
            "spatial/annotation_kinds.py",
            "spatial/annotation_normalize.py",
            "spatial/annotation_furniture.py",
            "spatial/annotation_regions.py",
            "spatial/annotation_groups.py",
            "spatial/sheet_regions/builder.py",
            "spatial/table_extractor.py",
            "spatial/table_lattice.py",
            "spatial/exclusion.py",
            "spatial/extractor_io.py",
            "reading/cad_escapes.py",
            "primitives/annotation_analyzer.py",
            "primitives/leaders.py",
            "primitives/view_collect.py",
            "documents/contexts.py",
            "core/io.py",
            "core/facts.py",
            "core/revision.py",
        ),
        input_keys=("documents", "presenter_view"),
        output_keys=("annotation_extractor",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="图名含说明/清单/目录整页不跑；其余页跨页家具 + 表/说明闸门 + 行栈成组后极性装配。不解析平法，不绑宿主。数据源 PresenterView。",
    ),
    PipelineUnit(
        id="dimension_extractor",
        title="尺寸提取器",
        group="extractor",
        depends_on=("L2_document_graph", "presenter_view"),
        invalidates=("L3_L4_spatial_observations",),
        code_paths=(
            "spatial/dimension_extractor.py",
            "spatial/dimension_native.py",
            "spatial/dimension_tch.py",
            "spatial/dimension_route.py",
            "spatial/dimension_exploded.py",
            "spatial/dimension_evidence.py",
            "spatial/dimension_chains.py",
            "spatial/dimension_semantics.py",
            "spatial/dimension_hosts.py",
            "spatial/dimension_assembly.py",
            "spatial/axis_dimension.py",
            "spatial/annotation_kinds.py",
            "spatial/annotation_normalize.py",
            "spatial/annotation_furniture.py",
            "spatial/annotation_extractor.py",
            "spatial/extractor_io.py",
            "source/tch_dimension.py",
            "primitives/view_collect.py",
            "primitives/leaders.py",
            "documents/contexts.py",
            "core/io.py",
            "core/facts.py",
            "core/revision.py",
        ),
        input_keys=("documents", "cad_ir", "source_libredwg"),
        output_keys=("dimension_extractor",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="原生 DIMENSION 自证优先，TCH 展成区间，炸开保底；数字先分流再谈失败。",
    ),
    PipelineUnit(
        id="reading_knowledge",
        title="LLM 读图（S1–S2b）",
        group="reading",
        depends_on=(
            "L2_document_graph",
            "title_block_extractor",
            "annotation_extractor",
        ),
        invalidates=(),
        code_paths=("reading", "llm", "core/antiforgery.py"),
        input_keys=("documents", "annotation_extractor"),
        output_keys=("knowledge",),
        param_keys=("use_llm",),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="基准、表格、说明条款、平法。平法消费标注提取器行栈。",
    ),
    PipelineUnit(
        id="L3_L4_spatial_observations",
        title="L3/L4 空间观察",
        group="stage",
        depends_on=(
            "L2_document_graph",
            "L2_evidence_index",
            "reading_knowledge",
            "axis_extractor",
            "annotation_extractor",
            "dimension_extractor",
            "table_extractor",
            "presenter_view",
        ),
        invalidates=(),
        code_paths=(
            "observations",
            "spatial",
            "llm",
            "primitives",
            "core",
            "disciplines",
        ),
        input_keys=(
            "libre",
            "cad_ir",
            "documents",
            "source_libredwg",
            "evidence_index",
            "knowledge",
            "axis_extractor",
            "annotation_extractor",
            "dimension_extractor",
            "table_extractor",
        ),
        output_keys=("spatial_observations",),
        param_keys=("building_name", "use_llm", "disciplines"),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="轴网装配、层高、构件候选、梁板通道；轴线、文字标注与尺寸包由提取器提供。",
    ),
    PipelineUnit(
        id="llm_adjudication",
        title="LLM 闭集裁决",
        group="adjudication",
        depends_on=(
            "L3_L4_spatial_observations",
            "reading_knowledge",
            "column_extractor",
            "beam_extractor",
            "slab_extractor",
            "table_extractor",
            "index_bubble",
            "dimension_extractor",
        ),
        invalidates=(),
        code_paths=(
            "adjudication/unit.py",
            "adjudication/cases.py",
            "adjudication/runner.py",
            "adjudication/applicator.py",
            "adjudication/fingerprint.py",
            "adjudication/knowledge.py",
            "reading/knowledge_cards/出版审查.md",
        ),
        input_keys=(
            "spatial_observations",
            "knowledge",
            "documents",
            "column_extractor",
            "beam_extractor",
            "slab_extractor",
            "table_extractor",
        ),
        output_keys=("adjudication",),
        param_keys=("use_llm", "disciplines"),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="身份投影之后、L5 之前：生成闭集案件；use_llm 才打供应商。写回默认关。",
    ),
    PipelineUnit(
        id="L5_assertions",
        title="L5 断言图",
        group="stage",
        depends_on=("L3_L4_spatial_observations", "reading_knowledge", "llm_adjudication"),
        invalidates=(),
        code_paths=("assertions", "reading", "llm"),
        input_keys=("spatial_observations", "documents", "knowledge"),
        output_keys=("assertions",),
        param_keys=("use_llm",),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="从观察写断言，并回写条款作用域。",
    ),
    PipelineUnit(
        id="L5_assertion_resolution",
        title="L5 属性裁决",
        group="stage",
        depends_on=("L5_assertions",),
        invalidates=(),
        code_paths=("assertions",),
        input_keys=("assertions",),
        output_keys=("assertion_resolution",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="adopted / conflicting / unknown，回放人工决定。",
    ),
    PipelineUnit(
        id="L6_building_model",
        title="L6 建筑对象",
        group="stage",
        depends_on=("L5_assertion_resolution", "L3_L4_spatial_observations"),
        invalidates=(),
        code_paths=("model", "assertions"),
        input_keys=("spatial_observations", "assertion_resolution", "knowledge"),
        output_keys=("building_model",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="柱/桩/承台/梁/板实例化，不补造缺失参数。",
    ),
    PipelineUnit(
        id="L7_geometry",
        title="L7 参数化几何",
        group="stage",
        depends_on=("L6_building_model",),
        invalidates=(),
        code_paths=("geometry",),
        input_keys=("building_model", "knowledge", "assertion_resolution"),
        output_keys=("geometry",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="竖向链求解与实体；无证据不挤出。",
    ),
    PipelineUnit(
        id="L8_context",
        title="L8 上下文卡片",
        group="stage",
        depends_on=("L7_geometry", "L6_building_model"),
        invalidates=(),
        code_paths=("context", "assertions"),
        input_keys=(
            "source_libredwg",
            "documents",
            "spatial_observations",
            "assertion_resolution",
            "building_model",
            "geometry",
        ),
        output_keys=("context",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="带证据链的对象卡片与 ContextPack。",
    ),
    PipelineUnit(
        id="project_indexes",
        title="项目索引",
        group="index",
        depends_on=("L8_context",),
        invalidates=(),
        code_paths=("indexes", "source", "assertions"),
        input_keys=(
            "source_libredwg",
            "documents",
            "evidence_index",
            "spatial_observations",
            "assertion_resolution",
            "building_model",
            "source_registry",
            "artifacts",
        ),
        output_keys=("indexes",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="块摘要与跨层查找。",
    ),
    PipelineUnit(
        id="project_store",
        title="引用库",
        group="index",
        depends_on=("project_indexes",),
        invalidates=(),
        code_paths=("storage", "indexes", "source", "assertions"),
        input_keys=(
            "contracts",
            "artifacts",
            "source_libredwg",
            "source_objectarx",
            "source_registry",
            "documents",
            "sheet_packages",
            "evidence_index",
            "knowledge",
            "spatial_observations",
            "assertions",
            "assertion_resolution",
            "building_model",
            "geometry",
            "context",
            "indexes",
        ),
        output_keys=("store",),
        param_keys=(),
        in_default_pipeline=True,
        hash_pipeline_code=False,
        description="SQLite 引用，权威仍在各层目录。",
    ),
]

# -- standalone extractors / reading slices (not in frozen --all loop) ------

_STANDALONE: list[PipelineUnit] = [
    PipelineUnit(
        id="reading.datums",
        title="工程基准提取",
        group="reading",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=("reading/datums.py", "llm", "core/antiforgery.py"),
        input_keys=("documents",),
        output_keys=("knowledge",),
        param_keys=("use_llm",),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="S1：±0.000、抗震、材料体系等总说明基准。",
    ),
    PipelineUnit(
        id="reading.schedules",
        title="表格结构化",
        group="reading",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=("reading/schedules.py", "llm", "core/antiforgery.py"),
        input_keys=("documents",),
        output_keys=("knowledge",),
        param_keys=("use_llm",),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="S2：层高表/柱表/桩表的 LLM 网格归位。",
    ),
    PipelineUnit(
        id="reading.notes",
        title="说明条款提取",
        group="reading",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=("reading/notes.py", "llm", "core/antiforgery.py"),
        input_keys=("documents",),
        output_keys=("knowledge",),
        param_keys=("use_llm",),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="S2：条款结构化；数值防伪 + 极性闸。",
    ),
    PipelineUnit(
        id="reading.rebar",
        title="平法标注解读",
        group="reading",
        depends_on=(
            "L2_document_graph",
            "reading.schedules",
            "annotation_extractor",
        ),
        invalidates=(),
        code_paths=("reading/rebar_notation.py", "llm", "core/antiforgery.py"),
        input_keys=("documents", "knowledge", "annotation_extractor"),
        output_keys=("knowledge",),
        param_keys=("use_llm",),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="S2b：消费标注提取器行栈，知识卡 + 三道防伪。缺表格产物时先跑 reading.schedules。",
    ),
    PipelineUnit(
        id="coverage_report",
        title="覆盖率报表",
        group="extractor",
        depends_on=(
            "axis_extractor",
            "annotation_extractor",
            "dimension_extractor",
            "L3_L4_spatial_observations",
        ),
        invalidates=(),
        code_paths=("evidence/coverage.py",),
        input_keys=("cad_ir", "documents"),
        output_keys=("coverage_report",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="三级漏斗与每实体裁决；unknown 是显性欠账。默认不进全量管线。",
    ),
    PipelineUnit(
        id="line_bucket_extractor",
        title="线种提取器",
        group="extractor",
        depends_on=("L2_document_graph", "region_extractor", "presenter_view"),
        invalidates=(),
        code_paths=("spatial/line_buckets.py", "spatial/plan_outlines.py"),
        input_keys=("documents", "cad_ir", "sheet_regions"),
        output_keys=("line_buckets",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="把每页 view lines 按落点分到结构信息/文字标注/图签/区外，并初判 line_kind。默认不进全量管线。",
    ),
    PipelineUnit(
        id="block_census_extractor",
        title="块普查提取器",
        group="extractor",
        depends_on=("L2_document_graph", "region_extractor", "presenter_view"),
        invalidates=(),
        code_paths=(
            "observations/block_identity.py",
            "evidence/block_census.py",
        ),
        input_keys=("documents", "cad_ir", "sheet_regions"),
        output_keys=("block_census",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="判死后剩余功能块普查；图例命名 + 平面 ≥2 次同构才 resolved。默认不进全量管线。",
    ),
    PipelineUnit(
        id="pipe_network",
        title="管线网络提取器",
        group="extractor",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=(
            "spatial/network_extractor.py",
            "disciplines/plumbing/rules/pipe_run.py",
            "disciplines/hvac/rules/duct_run.py",
            "primitives/view_collect.py",
            "primitives/coords.py",
            "documents/contexts.py",
            "core/io.py",
            "core/facts.py",
            "core/revision.py",
        ),
        input_keys=("documents", "cad_ir"),
        output_keys=("pipe_network",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="炸线链化 + 双线走廊 + 成网；身份由水暖规则包绑定，无号链保持 unresolved。默认不进全量管线。",
    ),
    PipelineUnit(
        id="device_blocks",
        title="设备块提取器",
        group="extractor",
        depends_on=("L2_document_graph",),
        invalidates=(),
        code_paths=(
            "spatial/device_block_extractor.py",
            "spatial/block_census.py",
            "disciplines/electrical/rules/device_blocks.py",
            "disciplines/electrical/rules/device_kinds.py",
            "primitives/view_collect.py",
            "documents/contexts.py",
            "core/io.py",
            "core/facts.py",
            "core/revision.py",
        ),
        input_keys=("documents", "cad_ir"),
        output_keys=("device_blocks",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="块普查 + ATTRIB 直读 + 图例样品命名（平面 ≥2 重复确认）。块名只作弱线索。默认不进全量管线。",
    ),
    PipelineUnit(
        id="underlay_previews",
        title="2D_shower",
        group="preview",
        depends_on=(),
        invalidates=(),
        code_paths=("preview/cli.py",),
        input_keys=("sheet_packages", "cad_ir"),
        output_keys=("underlay_previews",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="2D_shower：按切页包出整页原图（300 DPI、一墨、无叠层）。不进识别通道、不进默认管线、不被 --from 拉动。",
    ),
    PipelineUnit(
        id="audit_plot_coverage",
        title="可达性质检门",
        group="audit",
        depends_on=(),
        invalidates=(),
        code_paths=("audit/plot_coverage.py", "audit/plot_reachability.py"),
        input_keys=("sheet_packages", "cad_ir"),
        output_keys=("audit_plot_coverage",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="对 raw OBJECTS 做可达性分类，写出 audit/plot-coverage.json。有临摹清单时附 painted/handled 与 painted/plot_reachable。默认不进全量管线。",
    ),
    PipelineUnit(
        id="assembly_index",
        title="装配层归集",
        group="assembly",
        depends_on=(),
        invalidates=(),
        code_paths=("assembly/harvest.py", "spatial/annotation_host_link.py"),
        input_keys=(),
        output_keys=("assembly_index",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="只读现网字段投影 assembly_edge；不发明绑定、不进默认管线。",
    ),
    PipelineUnit(
        id="solid_objects",
        title="建筑墙叶固体投影",
        group="solids",
        depends_on=(),
        invalidates=(),
        code_paths=("solids/project.py",),
        input_keys=(),
        output_keys=("solid_objects",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="只投影当前 selected 墙叶与门窗洞。不发明墙，不拉回 rejected。",
    ),
    PipelineUnit(
        id="opening_height",
        title="门窗高度提取器",
        group="opening",
        depends_on=(),
        invalidates=(),
        code_paths=("disciplines/architecture/extractors/opening_height.py",),
        input_keys=(),
        output_keys=("opening_height",),
        param_keys=(),
        in_default_pipeline=False,
        hash_pipeline_code=False,
        description="轴立面 Path A 窗台。不重新识别门窗。无编号不成行。禁止 900 / 就近。",
    ),
]

UNITS: tuple[PipelineUnit, ...] = tuple(
    _DEFAULT
    + _STANDALONE
    + _embedded_extractor_units()
    + _structure_specialist_units()
)
_ids = [unit.id for unit in UNITS]
_duplicates = {item for item in _ids if _ids.count(item) > 1}
if _duplicates:
    raise RuntimeError(f"duplicate pipeline unit ids: {sorted(_duplicates)}")
_BY_ID = {unit.id: unit for unit in UNITS}

GROUPS: dict[str, tuple[str, ...]] = {
    "all": tuple(unit.id for unit in UNITS if unit.in_default_pipeline),
    "extractors": (
        "title_block_extractor",
        "axis_extractor",
        "table_extractor",
        "region_extractor",
        "annotation_extractor",
        "dimension_extractor",
    ),
    "reading_parts": (
        "reading.datums",
        "reading.schedules",
        "reading.notes",
        "reading.rebar",
    ),
    "mep_extractors": (
        "pipe_network",
        "device_blocks",
    ),
    "structure_specialists": tuple(
        unit.id for unit in UNITS if unit.group == "specialist_extractor"
    ),
    "spatial_downstream": (
        "L3_L4_spatial_observations",
        "llm_adjudication",
        "L5_assertions",
        "L5_assertion_resolution",
        "L6_building_model",
        "L7_geometry",
        "L8_context",
        "project_indexes",
        "project_store",
    ),
    "scene_inputs": (
        "vertical_system",
        "L6_building_model",
        "L7_geometry",
        "opening_height",
        "solid_objects",
    ),
    "identity_extractors": tuple(
        unit.id
        for unit in UNITS
        if unit.group == "extractor"
        and not unit.in_default_pipeline
        and unit.id
        not in {
            "coverage_report",
            "line_bucket_extractor",
            "block_census_extractor",
            "pipe_network",
            "device_blocks",
            "underlay_previews",
            "audit_plot_coverage",
        }
        and not unit.id.startswith("reading.")
    ),
}

# Embedded (not independently scheduled) pieces the user still asks about.
def _unit_component(component_id: str, kind: str, unit_id: str, path: str) -> Component:
    """与可跑单元 1:1 的组件条目：标题与描述以单元为唯一出处，禁止另抄一份。"""
    unit = _BY_ID[unit_id]
    return Component(component_id, unit.title, kind, unit_id, path, unit.description)


COMPONENTS: tuple[Component, ...] = (
    Component(
        "llm.runner",
        "LLM 应用器 / 任务框架",
        "llm",
        "reading_knowledge",
        "cdm_ir/llm/task_runner.py",
        "信封、采样、防伪校验器；业务模块不直接碰 CLI。",
    ),
    Component(
        "llm.adjudication",
        "LLM 闭集裁决",
        "llm",
        "llm_adjudication",
        "cdm_ir/adjudication/unit.py",
        "案件生成、闭集裁决、写回默认关。",
    ),
    Component(
        "llm.provider",
        "LLM 供应商",
        "llm",
        None,
        "cdm_ir/llm/provider.py",
        "complete / complete_many；Cursor 与 Codex 子后端。",
    ),
    Component(
        "llm.titleblock",
        "图签 LLM 任务",
        "llm",
        "title_block_extractor",
        "cdm_ir/llm/title_block.py",
        "图签字段归位，供图签阶梯第 4 级调用。",
    ),
    Component(
        "reading.orchestrator",
        "读图协奏器",
        "llm",
        "reading_knowledge",
        "cdm_ir/reading/orchestrator.py",
        "S0–S2b 并行调度，写 knowledge/ 与 reading_trace。",
    ),
    _unit_component("reading.datums", "llm", "reading.datums", "cdm_ir/reading/datums.py"),
    _unit_component(
        "reading.schedules", "llm", "reading.schedules", "cdm_ir/reading/schedules.py"
    ),
    _unit_component("reading.notes", "llm", "reading.notes", "cdm_ir/reading/notes.py"),
    _unit_component(
        "reading.rebar", "llm", "reading.rebar", "cdm_ir/reading/rebar_notation.py"
    ),
    Component(
        "reading.scope",
        "条款作用域绑定",
        "llm",
        "L5_assertions",
        "cdm_ir/reading/scope_binding.py",
        "把条款绑到 L5 对象闭集；嵌在断言阶段。",
    ),
    Component(
        "extractor.frames",
        "图框识别器",
        "extractor",
        "L2_document_graph",
        "cdm_ir/documents/frames.py",
        "块图框、标准幅面、空布局。",
    ),
    Component(
        "extractor.partition",
        "单页切分器",
        "extractor",
        "L2_sheet_packages",
        "cdm_ir/documents/partition.py",
        "按图框切出 sheet-packages。",
    ),
    _unit_component(
        "extractor.title_block",
        "extractor",
        "title_block_extractor",
        "cdm_ir/documents/title_block_ladder.py",
    ),
    Component(
        "extractor.directory",
        "目录闸门",
        "extractor",
        "L2_document_graph",
        "cdm_ir/documents/reconciliation.py",
        "图号 / 图名 / 左上角阅读序配对。",
    ),
    _unit_component(
        "extractor.axis", "extractor", "axis_extractor", "cdm_ir/spatial/axis_extractor.py"
    ),
    _unit_component(
        "extractor.annotation",
        "extractor",
        "annotation_extractor",
        "cdm_ir/spatial/annotation_extractor.py",
    ),
    _unit_component(
        "extractor.dimension",
        "extractor",
        "dimension_extractor",
        "cdm_ir/spatial/dimension_extractor.py",
    ),
    _unit_component(
        "extractor.table",
        "extractor",
        "table_extractor",
        "cdm_ir/spatial/table_extractor.py",
    ),
    _unit_component(
        "extractor.pipe_network",
        "extractor",
        "pipe_network",
        "cdm_ir/spatial/network_extractor.py",
    ),
    _unit_component(
        "extractor.device_blocks",
        "extractor",
        "device_blocks",
        "cdm_ir/spatial/device_block_extractor.py",
    ),
    Component(
        "extractor.grids",
        "轴网装配器",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/spatial/grids.py",
        "把各页轴线收成共享轴网；开间链优先、TCH 保底。",
    ),
    Component(
        "extractor.cells",
        "轴网板胞",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/spatial/cells.py",
        "正交轴网切出板胞。",
    ),
    Component(
        "extractor.loops",
        "闭环拼合",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/spatial/loops.py",
        "edgeminer 式边拼合。",
    ),
    Component(
        "extractor.storey_heights",
        "层高表收割",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/observations/storey_heights.py",
        "16G101 层高表邻域 + 说明/柱梯校核。",
    ),
    Component(
        "extractor.levels",
        "语义标高",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/observations/levels.py",
        "标高绑定；须 ≥2 次同值才 resolved。",
    ),
    Component(
        "extractor.candidates",
        "构件候选器",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/observations/candidates.py",
        "柱/桩/承台轮廓与标记。",
    ),
    Component(
        "extractor.beam_frames",
        "梁板通道",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/observations/frames.py",
        "梁双线配对、板胞、平法组投影。",
    ),
    _unit_component(
        "extractor.sheet_regions",
        "extractor",
        "region_extractor",
        "cdm_ir/spatial/sheet_regions",
    ),
    _unit_component(
        "evidence.coverage",
        "extractor",
        "coverage_report",
        "cdm_ir/evidence/coverage.py",
    ),
    _unit_component(
        "extractor.line_buckets",
        "extractor",
        "line_bucket_extractor",
        "cdm_ir/spatial/line_buckets.py",
    ),
    _unit_component(
        "extractor.block_census",
        "extractor",
        "block_census_extractor",
        "cdm_ir/observations/block_identity.py",
    ),
    _unit_component(
        "preview.underlay",
        "extractor",
        "underlay_previews",
        "cdm_ir/preview/cli.py",
    ),
    _unit_component(
        "audit.plot_coverage",
        "extractor",
        "audit_plot_coverage",
        "cdm_ir/audit/plot_coverage.py",
    ),
    Component(
        "extractor.labels",
        "标签指派",
        "extractor",
        "L3_L4_spatial_observations",
        "cdm_ir/observations/labels.py",
        "编号文字到轮廓的就近 / LLM 消歧。",
    ),
    Component(
        "tch.axis",
        "TCH_AXIS_LABEL",
        "tch",
        "L1_libredwg_facts",
        "cdm_ir/source/tch_axis.py",
        "天正轴号文字位流。",
    ),
    Component(
        "tch.drawingindex",
        "TCH_DRAWINGINDEX",
        "tch",
        "L1_libredwg_facts",
        "cdm_ir/source/tch_drawingindex.py",
        "天正轴号圈位流。",
    ),
    Component(
        "tch.dimension",
        "TCH_DIMENSION2",
        "tch",
        "L1_libredwg_facts",
        "cdm_ir/source/tch_dimension.py",
        "天正尺寸标注位流。",
    ),
    Component(
        "tch.north",
        "TCH_NORTHTHUMB",
        "tch",
        "L1_libredwg_facts",
        "cdm_ir/source/tch_north.py",
        "天正指北针位流。",
    ),
)

COMPONENTS = COMPONENTS + tuple(
    _unit_component(
        f"extractor.{unit.id}",
        "extractor",
        unit.id,
        f"cdm_ir/{unit.code_paths[0]}" if unit.code_paths else "cdm_ir/extractors/registry.py",
    )
    for unit in UNITS
    if unit.id in GROUPS["identity_extractors"]
)


def get_unit(unit_id: str) -> PipelineUnit:
    try:
        return _BY_ID[unit_id]
    except KeyError as error:
        raise KeyError(f"unknown unit: {unit_id}") from error


def default_pipeline_ids() -> tuple[str, ...]:
    return tuple(unit.id for unit in UNITS if unit.in_default_pipeline)


UNIT_TOKEN_ALIASES: dict[str, str] = {
    "2d_shower": "underlay_previews",
    "2D_shower": "underlay_previews",
    "效果展示器": "underlay_previews",
    "临摹器": "underlay_previews",
}


def resolve_unit_token(token: str) -> str | tuple[str, ...]:
    """Map a CLI token to one unit id or a group of ids.

    Tokens are canonical ids, group names, or the small alias map
    (2D_shower / 效果展示器 / 临摹器 → underlay_previews).
    """

    key = token.strip()
    if not key:
        raise KeyError("empty unit token")
    if key in GROUPS:
        return GROUPS[key]
    if key in _BY_ID:
        return key
    alias = UNIT_TOKEN_ALIASES.get(key)
    if alias is None:
        alias = UNIT_TOKEN_ALIASES.get(key.casefold())
    if alias is not None:
        return alias
    raise KeyError(f"unknown unit or group: {token}")


def expand_tokens(tokens: Sequence[str]) -> list[str]:
    seen: list[str] = []
    for token in tokens:
        resolved = resolve_unit_token(token)
        ids = resolved if isinstance(resolved, tuple) else (resolved,)
        for unit_id in ids:
            if unit_id not in seen:
                seen.append(unit_id)
    return seen


def unit_by_id() -> dict[str, PipelineUnit]:
    return dict(_BY_ID)


def dependents_of(unit_id: str) -> tuple[str, ...]:
    """Units that list ``unit_id`` as a dependency or invalidation target."""

    found: list[str] = []
    for unit in UNITS:
        if unit_id in unit.depends_on:
            if unit.id != unit_id and unit.id not in found:
                found.append(unit.id)
    # Also: units invalidated *by* this unit.
    source = get_unit(unit_id)
    for other in source.invalidates:
        if other not in found:
            found.append(other)
    return tuple(found)


def transitive_dependents(unit_id: str) -> list[str]:
    ordered: list[str] = []
    stack = list(dependents_of(unit_id))
    seen = {unit_id}
    while stack:
        current = stack.pop(0)
        if current in seen:
            continue
        seen.add(current)
        ordered.append(current)
        stack.extend(dependents_of(current))
    return _topo_sort(ordered)


def required_dependencies(unit_ids: Sequence[str]) -> list[str]:
    needed: set[str] = set(unit_ids)
    changed = True
    while changed:
        changed = False
        for unit_id in list(needed):
            for dep in get_unit(unit_id).depends_on:
                if dep not in needed:
                    needed.add(dep)
                    changed = True
    return _topo_sort(needed)


def _topo_sort(unit_ids: Sequence[str]) -> list[str]:
    rank = {unit.id: index for index, unit in enumerate(UNITS)}
    unique = list(dict.fromkeys(unit_ids))
    unique.sort(key=lambda item: rank.get(item, len(rank)))
    return unique


def inventory_payload() -> dict[str, object]:
    by_kind: dict[str, list[dict[str, object]]] = {}
    for item in COMPONENTS:
        by_kind.setdefault(item.kind, []).append(
            {
                "id": item.id,
                "title": item.title,
                "runnable": item.runnable,
                "path": item.path,
                "description": item.description,
            }
        )
    runnable = [
        {
            "id": unit.id,
            "title": unit.title,
            "group": unit.group,
            "depends_on": list(unit.depends_on),
            "in_default_pipeline": unit.in_default_pipeline,
            "description": unit.description,
        }
        for unit in UNITS
    ]
    return {
        "component_count": len(COMPONENTS),
        "runnable_unit_count": len(UNITS),
        "default_pipeline_count": len(default_pipeline_ids()),
        "standalone_count": sum(1 for unit in UNITS if not unit.in_default_pipeline),
        "components_by_kind": {key: len(value) for key, value in by_kind.items()},
        "components": by_kind,
        "runnable_units": runnable,
        "groups": {key: list(value) for key, value in GROUPS.items()},
    }
