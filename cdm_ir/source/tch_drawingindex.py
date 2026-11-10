"""TCH_DRAWINGINDEX (TDbSymbDrawingIndex) 私有位流解码器.

逆向标定样本：测试图（97f4e618fb65）全部 48 个实例（固定 883 位，
逐位方差图跨 48 实例对齐），详见 docs/tch-drawingindex-位流格式.md。
本图中该类型全部用作**轴号圈**（圈内单字符 1/2/3/4/A/B，四页每页 12 个），
"被索引图号"字符串字段存在但全部为空——即本图没有跨页索引引用；
字段语义按天正索引符号（圈内文字 + 图号 + 比例）建模，遇到非空图号
原样输出交上游互证（图纸目录命中率检查）。

已标定布局（位偏移，48 实例一致）：

- bit 180 / 244：锚点 (x, y)，裸 RD×2（与图框 bbox 同一坐标系，
  48/48 落在其所属页图框内已互证）；
- bit 378 / 444：RD 3.5 / 9.0（纸面 mm，疑似字高/圈径，未定名）；
- bit 590 起字符串链（TU）：圈内文字（index_text）→ 被索引图号
  （target_text，本样本全空）→ 比例串（如 ``1:100``）；
- 其后为空串与 DWG 句柄流（含随自身 handle 线性变化的引用，未标定）。

护栏：TU 链在 590 解不出或圈内文字不合法/坐标不可信时返回 undecodable；
比例串不匹配 ``\\d+:\\d+`` 记 hypothesis 降级（layout_suspect）。
锚点是否落在图框内由消费方（跨页引用网络 / grids）做最终互证。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.source.tch_bits import (
    bits_from_hex,
    header_fingerprint_ok,
    iter_unknown_records,
    read_double,
    read_tu_string,
)

TCH_DRAWINGINDEX_DXF_NAME = "TCH_DRAWINGINDEX"
ANCHOR_X_BIT = 180
ANCHOR_Y_BIT = 244
STRING_CHAIN_BIT = 590
INDEX_TEXT_RE = re.compile(r"^[0-9A-Za-z/\-]{1,8}$")
SCALE_RE = re.compile(r"^\d+:\d+$")
MAX_COORDINATE = 1e9


@dataclass(frozen=True)
class TchDrawingIndexDecode:
    """One TCH_DRAWINGINDEX record decoded (or honestly refused)."""

    handle: str
    status: str
    index_text: str | None = None
    target_text: str | None = None
    scale_text: str | None = None
    anchor: Mapping[str, Any] | None = None
    reason: str | None = None

    @property
    def decoded(self) -> bool:
        return self.status == "decoded"


def decode_drawing_index_symbols(
    raw_libredwg_path: str | Path,
) -> list[TchDrawingIndexDecode]:
    return [
        decode_unknown_bits(
            record["unknown_bits"],
            record["num_unknown_bits"],
            handle=record["handle"],
        )
        for record in iter_unknown_records(
            raw_libredwg_path, TCH_DRAWINGINDEX_DXF_NAME
        )
    ]


def decode_unknown_bits(
    unknown_bits: Any,
    num_unknown_bits: Any,
    *,
    handle: str,
) -> TchDrawingIndexDecode:
    try:
        bits = bits_from_hex(unknown_bits, num_unknown_bits)
    except (TypeError, ValueError):
        bits = None
    if not bits or len(bits) < STRING_CHAIN_BIT + 16:
        return _undecodable(handle, "empty_or_short_bitstream")
    try:
        return _decode(bits, handle)
    except Exception:  # noqa: BLE001 - malformed variants must not crash
        return _undecodable(handle, "unexpected_bitstream_shape")


def _decode(bits: list[int], handle: str) -> TchDrawingIndexDecode:
    if not header_fingerprint_ok(bits):
        return _undecodable(handle, "tch_header_fingerprint_missing")
    chain = _read_string_chain(bits)
    if chain is None:
        return _undecodable(handle, "string_chain_unreadable")
    index_text, target_text, scale_text = chain
    if not INDEX_TEXT_RE.fullmatch(index_text):
        return _undecodable(handle, "index_text_invalid")
    if target_text and len(target_text) > 32:
        return _undecodable(handle, "target_text_implausible")
    status = "decoded"
    reason = None
    if not SCALE_RE.fullmatch(scale_text):
        # 比例串错位说明布局可能变了；文字仍可能有效，如实降级。
        status = "layout_suspect"
        reason = "scale_string_mismatch"
    anchor = _read_anchor(bits)
    if anchor is None:
        status = "layout_suspect"
        reason = (reason + "+anchor_unreadable") if reason else "anchor_unreadable"
    return TchDrawingIndexDecode(
        handle=handle,
        status=status,
        index_text=index_text,
        target_text=target_text or None,
        scale_text=scale_text,
        anchor=anchor,
        reason=reason,
    )


def _read_string_chain(bits: list[int]) -> tuple[str, str, str] | None:
    position = STRING_CHAIN_BIT
    texts: list[str] = []
    for _ in range(3):
        parsed = read_tu_string(bits, position)
        if parsed is None:
            return None
        text, position = parsed
        texts.append(text)
    return texts[0], texts[1], texts[2]


def _read_anchor(bits: list[int]) -> Mapping[str, Any] | None:
    if len(bits) < ANCHOR_Y_BIT + 64:
        return None
    x = read_double(bits, ANCHOR_X_BIT)
    y = read_double(bits, ANCHOR_Y_BIT)
    if not all(math.isfinite(v) and abs(v) < MAX_COORDINATE for v in (x, y)):
        return None
    return {
        "position": [x, y],
        "coordinate_space": "source_block_local",
        "meaning": "index_symbol_anchor",
    }


def _undecodable(handle: str, reason: str) -> TchDrawingIndexDecode:
    return TchDrawingIndexDecode(handle=handle, status="undecodable", reason=reason)
