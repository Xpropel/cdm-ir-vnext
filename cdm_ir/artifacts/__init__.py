"""L0 原始制品层：源 DWG 身份 + 双解析器未改动的原始导出。

这是 ``cdm_ir/framework/catalog.py`` 中 ``compiler.l0`` 与
``compiler.l0.catalog`` 两个模块的落盘实现。公开接口只有一个：

.. code-block:: python

    from cdm_ir.artifacts import build_artifact_catalog

    manifest = build_artifact_catalog(
        dwg_path=...,
        libredwg_result_root=...,
        objectarx_result_root=...,
        output_dir=...,
    )

记录类型遵循 ``cdm_ir/contracts/vocabulary.py`` 的 L0 对象契约：
``DrawingArtifact`` / ``ArtifactRevision`` / ``RawExport`` / ``ArtifactRelation``。
原始解析结果目录只登记、不复制（``referenced, not copied``）。
"""

from __future__ import annotations

from .builder import (
    LAYER_ID,
    PACKAGE_KIND,
    SCHEMA_VERSION,
    build_artifact_catalog,
)

__all__ = [
    "LAYER_ID",
    "PACKAGE_KIND",
    "SCHEMA_VERSION",
    "build_artifact_catalog",
]
