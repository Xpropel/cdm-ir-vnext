"""标注分析器已搬 cdm_ir.primitives.annotation_analyzer（spatial 层也要用）。

保留本模块作转发壳；observations 内既有 import 不需要改。
"""

from cdm_ir.primitives.annotation_analyzer import (
    POLARITY_END_IS_TEXT,
    POLARITY_START_IS_TEXT,
    RULE_ID,
    Annotation,
    AnnotationSegment,
    assign_companion_paths,
    bind_object_end,
    disambiguate_hosts_by_approach,
    identify_annotation_segments,
    object_end_approach_vector,
    pair_annotation_companions,
    rank_companion_segments,
    resolve_polarity,
    signature_style,
)

__all__ = [
    "POLARITY_END_IS_TEXT",
    "POLARITY_START_IS_TEXT",
    "RULE_ID",
    "Annotation",
    "AnnotationSegment",
    "assign_companion_paths",
    "bind_object_end",
    "disambiguate_hosts_by_approach",
    "identify_annotation_segments",
    "object_end_approach_vector",
    "pair_annotation_companions",
    "rank_companion_segments",
    "resolve_polarity",
    "signature_style",
]
