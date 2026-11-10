"""Public L2 document-graph objects."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar, Dict, List, Optional


SCHEMA_VERSION = "0.1.0"


class DocumentObject:
    """Shared serialization interface for persisted document objects."""

    object_type: ClassVar[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": self.object_type,
            **asdict(self),
        }


@dataclass(frozen=True)
class DrawingSet(DocumentObject):
    object_type: ClassVar[str] = "DrawingSet"
    drawing_set_id: str
    artifact_revision_ref: str
    coordinate_frame_ref: str
    directory_ref: str
    sheet_refs: List[str]


@dataclass(frozen=True)
class DrawingDirectory(DocumentObject):
    object_type: ClassVar[str] = "DrawingDirectory"
    drawing_directory_id: str
    drawing_set_ref: str
    title: str
    bbox: List[float]
    bbox_basis: str
    declared_sheet_refs: List[str]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class DeclaredSheet(DocumentObject):
    object_type: ClassVar[str] = "DeclaredSheet"
    declared_sheet_id: str
    drawing_directory_ref: str
    sequence: int
    drawing_number: str
    title: str
    discipline: Optional[str]
    declared_format: Optional[str]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class TitleBlockTemplate(DocumentObject):
    object_type: ClassVar[str] = "TitleBlockTemplate"
    title_block_template_id: str
    name: str
    attribute_tags: List[str]
    definition_owner_refs: List[str]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class TitleBlock(DocumentObject):
    object_type: ClassVar[str] = "TitleBlock"
    title_block_id: str
    template_ref: str
    drawing_number: str
    title: str
    scale: str
    insertion_point: List[float]
    frame_bbox: Optional[List[float]]
    frame_spec: Optional[Dict[str, Any]]
    insert_ref: Dict[str, Any]
    attribute_refs: List[Dict[str, Any]]
    xrecord_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class Sheet(DocumentObject):
    object_type: ClassVar[str] = "Sheet"
    sheet_id: str
    drawing_set_ref: str
    drawing_number: str
    title: str
    discipline: Optional[str]
    scale: str
    bbox: Optional[List[float]]
    coordinate_frame_ref: str
    title_block_ref: str
    declared_sheet_ref: Optional[str]
    view_refs: List[str]
    source_refs: List[Dict[str, Any]]
    # The number the title block states, e.g. 12/33. ``drawing_number`` is the
    # page key every id is built from and has to exist and be unique, which a
    # stated number is not obliged to be, so the two are kept apart.
    title_block_drawing_number: Optional[str] = None
    # World units per paper millimetre, from the frame's own paper match. Only
    # a frame that measured itself against a standard format knows this; a
    # title block states the drawing's scale, which is a different number.
    plot_scale: Optional[float] = None
    # Per-field provenance: which text entities the 图名 and the ``n/N`` were
    # read off, keyed by field name. Cross-checking a drawing against a
    # construction document has to cite the entity a value came from, and the
    # sheet's mixed ``source_refs`` cannot say which ref answers which field.
    title_block_refs: Optional[Dict[str, List[Dict[str, Any]]]] = None


@dataclass(frozen=True)
class View(DocumentObject):
    object_type: ClassVar[str] = "View"
    view_id: str
    sheet_ref: str
    name: str
    view_type: str
    bbox: Optional[List[float]]
    extent_basis: str
    coordinate_frame_ref: str
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class SheetContext(DocumentObject):
    """Compact L2 handoff record used by every downstream sheet workflow."""

    object_type: ClassVar[str] = "SheetContext"
    sheet_context_id: str
    sheet_id: str
    view_id: str
    drawing_number: str
    original_title: str
    normalized_title: str
    declared_title: Optional[str]
    discipline: Optional[str]
    sheet_category: str
    view_type: str
    level_scope_raw: Optional[str]
    frame_format: Optional[str]
    scale: str
    frame_spec: Optional[Dict[str, Any]]
    bbox: Optional[List[float]]
    coordinate_frame_ref: str
    source_refs: List[Dict[str, Any]]
    # 出图比例来源审计（闭集：title_block_text / frame_spec_ratio / fallback）。
    # fallback 表示落到 DEFAULT_SHEET_SCALE 默认回退——下游报表必须计数报警。
    scale_source: str = "fallback"
    # 通道分流（唯一映射表在 documents/channels.py，按 view_type/sheet_category
    # 闭集决策）。geometry_channel：轴线/标注/尺寸/分区提取器处理；
    # reading_channel：总说明/系统图/材料表/目录走 LLM 表格与条款通道。
    # 两者可同时为 True。旧产物缺这两个字段时下游按现行为回退。
    geometry_channel: bool = True
    reading_channel: bool = False
    # 图名点名的平法图种集合。主 view_type 仍是领衔图种；混合图可叠加。
    # 旧产物缺此字段时，下游按图名补算，不得假定只有一个通道。
    view_channels: List[str] = field(default_factory=list)
    # 图签自报的图号（如 12/33）。drawing_number 是页主键、必存在必唯一，
    # 自报图号两条都不保证，所以并列而不覆盖。
    title_block_drawing_number: Optional[str] = None
    # 图框按标准幅面量出的世界单位/纸面毫米。没有比例文字也没有 frame_spec 的
    # 几何图框只剩这一个真实来源，缺了就落回 1:100，世界→纸面换算全线偏一百倍。
    plot_scale: Optional[float] = None


@dataclass(frozen=True)
class Region(DocumentObject):
    object_type: ClassVar[str] = "Region"
    region_id: str
    sheet_ref: str
    view_ref: Optional[str]
    parent_region_ref: Optional[str]
    region_type: str
    name: str
    bbox: List[float]
    bbox_basis: str
    source_occurrence_refs: List[Dict[str, Any]]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class Table(DocumentObject):
    object_type: ClassVar[str] = "Table"
    table_id: str
    sheet_ref: str
    view_ref: str
    region_ref: str
    table_type: str
    title: str
    bbox: List[float]
    bbox_basis: str
    structure_status: str
    row_count: int
    column_count: int
    cell_refs: List[str]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class TableCell(DocumentObject):
    object_type: ClassVar[str] = "TableCell"
    table_cell_id: str
    table_ref: str
    row_index: int
    column_index: int
    column_name: Optional[str]
    text: str
    bbox: List[float]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class Annotation(DocumentObject):
    object_type: ClassVar[str] = "Annotation"
    annotation_id: str
    sheet_ref: str
    view_ref: str
    region_ref: str
    annotation_type: str
    text: str
    bbox: List[float]
    source_occurrence_ref: Dict[str, Any]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class DrawingReference(DocumentObject):
    object_type: ClassVar[str] = "DrawingReference"
    drawing_reference_id: str
    sheet_ref: str
    view_ref: str
    region_ref: str
    reference_kind: str
    raw_text: str
    target_drawing_number: Optional[str]
    target_sheet_ref: Optional[str]
    source_refs: List[Dict[str, Any]]


@dataclass(frozen=True)
class DocumentRelation:
    relation_id: str
    relation_type: str
    source_ref: str
    target_ref: str
    evidence_refs: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "relation_type": self.relation_type,
            **asdict(self),
        }
