"""TCH_AXIS_LABEL (TDbAxisLabelSet) 私有位流解码器（证据阶梯第 1 级 evidenced_direct）.

libredwg 把天正代理实体导出为 ``UNKNOWN_ENT``，私有数据完整保留在
``unknown_bits``（十六进制串，MSB-first 位序，有效位数 ``num_unknown_bits``）。
位流为 DWG 位打包格式（R2007+），字段间无自描述边界。以下布局由
测试图 4 个样本（5A0DD/5A0E0/5A0E3/5A0E6）逐位标定，详见
docs/tch-axis-label-位流格式.md：

- bit 115/179 与 243/307：两个 RD2D 点（RD = 64 位 LE double），
  为该轴号集合第一根轴线段的起止点（块内坐标系）。数字轴集合为
  竖直段（x 相等），字母轴集合为水平段（y 相等）。
- bit 399 起：轴距序列，每条为 BD（2 位标志 ``00`` + RD）；条目间夹有
  未标定的变长字段，故轴距用「干净且孤立的 double 扫描」提取：
  全位偏移读 64 位 LE double，保留数值干净（距 0.01mm 圆整值绝对
  误差 ≤1e-6）、与其他命中不重叠（排除错位叠读）、且落在轴距值域
  [100, 1e6] mm 的命中，位偏移升序即轴距顺序。
- 位流尾部为字符串流：TU 串链（TU = BS 长度前缀 + UTF-16LE 码元，
  BS 为 DWG bitshort）。先是属性名串「变前项排列编号」，随后逐条
  单字符轴号 TU 串（如 '1','2','3','4' 或 'A','B'），空串或非法串终止。

防天正版本差异护栏：本解码器只做特征定位，找不到标记串、标签链
或轴距数量不自洽时如实返回 undecodable，绝不猜测；解码结果必须再经
``cdm_ir.spatial.grids`` 的锚点校验（标签数=轴线数、轴距与实测间距
1mm 容差互证）才允许把轴号升级为 evidenced_direct。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.source.tch_bits import (
    bits_from_hex as _bits_from_hex,
    iter_unknown_records,
    read_bytes as _read_bytes,
    read_double as _read_double,
    read_tu_string as _read_tu_string,
    scan_clean_isolated_doubles,
)

TCH_AXIS_LABEL_DXF_NAME = "TCH_AXIS_LABEL"
LABEL_PROPERTY_MARKER = "变前项排列编号"
ANCHOR_BIT_OFFSETS = (115, 179, 243, 307)
ANCHOR_REGION = (107, 371)
SPACING_RANGE_MM = (100.0, 1_000_000.0)
CLEAN_MAGNITUDE_RANGE = (1.0, 10_000_000.0)
CLEAN_ABSOLUTE_TOLERANCE = 1e-6
AXIS_ALIGNMENT_TOLERANCE_MM = 1.0
LABEL_RE = re.compile(r"^[0-9A-Za-z/\-]{1,8}$")
NUMERIC_FAMILY_RE = re.compile(r"^\d{1,3}$")
LETTER_FAMILY_RE = re.compile(r"^[A-Z]{1,3}$")
MAX_LABEL_STRINGS = 64


@dataclass(frozen=True)
class TchAxisLabelDecode:
    """One TCH_AXIS_LABEL record decoded (or honestly refused)."""

    handle: str
    status: str
    labels: tuple[str, ...] = ()
    spacings: tuple[float, ...] = ()
    anchor: Mapping[str, Any] | None = None
    label_family: str | None = None
    reason: str | None = None

    @property
    def decoded(self) -> bool:
        return self.status == "decoded"


def decode_axis_label_sets(
    raw_libredwg_path: str | Path,
) -> list[TchAxisLabelDecode]:
    """Decode every TCH_AXIS_LABEL record found in a raw libredwg export."""

    return [
        decode_unknown_bits(
            record["unknown_bits"],
            record["num_unknown_bits"],
            handle=record["handle"],
        )
        for record in iter_unknown_records(raw_libredwg_path, TCH_AXIS_LABEL_DXF_NAME)
    ]


def decode_unknown_bits(
    unknown_bits: Any,
    num_unknown_bits: Any,
    *,
    handle: str,
) -> TchAxisLabelDecode:
    """Decode one unknown_bits payload; never raises on malformed input."""

    try:
        bits = _bits_from_hex(unknown_bits, num_unknown_bits)
    except (TypeError, ValueError):
        bits = None
    if not bits or len(bits) < 16:
        return _undecodable(handle, "empty_or_invalid_bitstream")
    try:
        return _decode(bits, handle)
    except Exception:  # noqa: BLE001 - malformed variants must not crash
        return _undecodable(handle, "unexpected_bitstream_shape")


def _decode(bits: list[int], handle: str) -> TchAxisLabelDecode:
    marker = _find_marker_string(bits)
    if marker is None:
        return _undecodable(handle, "label_marker_not_found")
    marker_start, chain_start = marker
    labels = _walk_label_chain(bits, chain_start)
    if not labels:
        return _undecodable(handle, "no_label_strings_after_marker")
    spacings = _scan_spacings(bits, region_end=marker_start)
    if len(spacings) != len(labels) - 1:
        return _undecodable(
            handle,
            f"spacing_count_{len(spacings)}_inconsistent_with_{len(labels)}_labels",
        )
    return TchAxisLabelDecode(
        handle=handle,
        status="decoded",
        labels=tuple(labels),
        spacings=tuple(spacings),
        anchor=_read_anchor(bits),
        label_family=_classify_family(labels),
    )


def _undecodable(handle: str, reason: str) -> TchAxisLabelDecode:
    return TchAxisLabelDecode(handle=handle, status="undecodable", reason=reason)


def _classify_family(labels: list[str]) -> str | None:
    if all(NUMERIC_FAMILY_RE.fullmatch(label) for label in labels):
        return "numeric"
    if all(LETTER_FAMILY_RE.fullmatch(label.upper()) for label in labels):
        return "letter"
    return None


def _find_marker_string(bits: list[int]) -> tuple[int, int] | None:
    """Locate the marker TU string; return (tu_start, next_string_offset)."""

    pattern = LABEL_PROPERTY_MARKER.encode("utf-16-le")
    span = 8 * len(pattern)
    for offset in range(0, len(bits) - span + 1):
        if _read_bytes(bits, offset, len(pattern)) != pattern:
            continue
        for tu_start in (offset - 10, offset - 18, offset - 2):
            if tu_start < 0:
                continue
            parsed = _read_tu_string(bits, tu_start)
            if parsed is not None and parsed[0] == LABEL_PROPERTY_MARKER:
                return tu_start, parsed[1]
    return None


def _walk_label_chain(bits: list[int], offset: int) -> list[str]:
    labels: list[str] = []
    position = offset
    while len(labels) < MAX_LABEL_STRINGS:
        parsed = _read_tu_string(bits, position)
        if parsed is None:
            break
        text, position = parsed
        if not LABEL_RE.fullmatch(text):
            break
        labels.append(text)
    return labels


def _scan_spacings(bits: list[int], *, region_end: int) -> list[float]:
    """Clean, isolated doubles in the numeric region, in stream order."""

    isolated = scan_clean_isolated_doubles(
        bits,
        region_end=region_end,
        magnitude_range=CLEAN_MAGNITUDE_RANGE,
        absolute_tolerance=CLEAN_ABSOLUTE_TOLERANCE,
    )
    return [
        value
        for offset, value in isolated
        if not ANCHOR_REGION[0] <= offset < ANCHOR_REGION[1]
        and SPACING_RANGE_MM[0] <= abs(value) <= SPACING_RANGE_MM[1]
    ]


def _read_anchor(bits: list[int]) -> Mapping[str, Any] | None:
    """First-axis segment stored as two RD2D points at fixed bit offsets."""

    if len(bits) < ANCHOR_BIT_OFFSETS[-1] + 64:
        return None
    values = [_read_double(bits, offset) for offset in ANCHOR_BIT_OFFSETS]
    if not all(math.isfinite(value) and abs(value) < 1e9 for value in values):
        return None
    start = (values[0], values[1])
    end = (values[2], values[3])
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    if length <= AXIS_ALIGNMENT_TOLERANCE_MM:
        return None
    orientation = None
    if abs(end[0] - start[0]) <= AXIS_ALIGNMENT_TOLERANCE_MM:
        orientation = "vertical"
    elif abs(end[1] - start[1]) <= AXIS_ALIGNMENT_TOLERANCE_MM:
        orientation = "horizontal"
    return {
        "start": [start[0], start[1]],
        "end": [end[0], end[1]],
        "orientation": orientation,
        "coordinate_space": "source_block_local",
        "meaning": "first_labelled_axis_segment",
    }
