"""不向上依赖的基座：JSONL IO、CAD-IR 事实加载、修订指纹、文本防伪、出图可见性。

任何 cdm_ir 包都可以引它；它不引任何 cdm_ir 包。
"""

from .facts import CadFacts, load_cad_facts
from .io import (
    iter_jsonl,
    iter_jsonl_lenient,
    iter_jsonl_strict,
    read_jsonl,
    read_jsonl_lenient,
    write_json,
    write_jsonl,
    write_jsonl_compact,
)
from .plot_visibility import (
    entity_invisible,
    is_closed_bulge_loop,
    is_non_plot_layer,
    is_plot_visible,
    layer_suppressed,
)
from .revision import revision_key

__all__ = [
    "CadFacts",
    "entity_invisible",
    "is_closed_bulge_loop",
    "is_non_plot_layer",
    "is_plot_visible",
    "iter_jsonl",
    "iter_jsonl_lenient",
    "iter_jsonl_strict",
    "layer_suppressed",
    "load_cad_facts",
    "read_jsonl",
    "read_jsonl_lenient",
    "revision_key",
    "write_json",
    "write_jsonl",
    "write_jsonl_compact",
]
