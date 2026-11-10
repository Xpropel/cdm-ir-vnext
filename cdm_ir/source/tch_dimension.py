"""TCH_DIMENSION2 (TDbDimension2) 私有位流解码器（天正连续标注）.

逆向标定样本：测试图（97f4e618fb65）全部 40 个实例（475/539/611/675 位
四个长度组，跨实例对齐 + 组间差分定位变长字段），详见
docs/tch-dimension2-位流格式.md。

已标定布局（位偏移；bit 94 起为 BD 链，BD 变长故其后偏移随内容浮动）：

- bit 94：BD 起点 x；紧接 BD 起点 y（与图框 bbox 同一坐标系）；
- BD 未定名字段（本样本恒 0.0）；
- BD 标注方向角 rotation（弧度：0=水平、π/2=竖直，样本 5A138=2.104）；
- BD 尺寸线偏移 offset_mm（纸面 mm，垂直于标注方向；同位置
  总尺寸线与分尺寸线实测恒差 8mm）；
- BD 未定名字段（本样本恒 1.0，用作布局护栏）;
- RC（8 位）值个数 count；
- count × BD 尺寸值序列（mm，沿方向角正向从起点排布）。

尺寸值护栏：全部值须为干净 mm（距 0.01mm 圆整误差 ≤1e-6）且落在
[1, 1e6]，通过则 status=decoded（kind=linear）；若唯一值落在 (0, 2π)
且非干净 mm，按角度标注假设返回 status=provisional（kind=angular，
样本 5A138 实证：其值 1.0376 rad 与指北针角 0.5332 rad 之和恰为 π/2）；
其余情况 undecodable，不猜测。互证（分尺寸求和=总尺寸、起点+Σ值
落在末轴）由消费方完成。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cdm_ir.source.tch_bits import (
    bits_from_hex,
    header_fingerprint_ok,
    iter_unknown_records,
    read_bitdouble,
    read_uint,
)

TCH_DIMENSION2_DXF_NAME = "TCH_DIMENSION2"
BD_CHAIN_BIT = 94
MAX_VALUE_COUNT = 64
VALUE_RANGE_MM = (1.0, 1_000_000.0)
CLEAN_ABSOLUTE_TOLERANCE = 1e-6
MAX_COORDINATE = 1e9
MAX_OFFSET_MM = 10_000.0


@dataclass(frozen=True)
class TchDimension2Decode:
    """One TCH_DIMENSION2 record decoded (or honestly refused)."""

    handle: str
    status: str
    kind: str | None = None
    start: tuple[float, float] | None = None
    rotation: float | None = None
    offset_mm: float | None = None
    values: tuple[float, ...] = ()
    reason: str | None = None

    @property
    def decoded(self) -> bool:
        return self.status == "decoded"

    @property
    def end(self) -> tuple[float, float] | None:
        """起点 + Σ值沿方向角推出的末端（linear 时有效）。"""

        if self.kind != "linear" or self.start is None or self.rotation is None:
            return None
        total = sum(self.values)
        return (
            self.start[0] + total * math.cos(self.rotation),
            self.start[1] + total * math.sin(self.rotation),
        )


def decode_dimension2_records(
    raw_libredwg_path: str | Path,
) -> list[TchDimension2Decode]:
    return [
        decode_unknown_bits(
            record["unknown_bits"],
            record["num_unknown_bits"],
            handle=record["handle"],
        )
        for record in iter_unknown_records(raw_libredwg_path, TCH_DIMENSION2_DXF_NAME)
    ]


def decode_unknown_bits(
    unknown_bits: Any,
    num_unknown_bits: Any,
    *,
    handle: str,
) -> TchDimension2Decode:
    try:
        bits = bits_from_hex(unknown_bits, num_unknown_bits)
    except (TypeError, ValueError):
        bits = None
    if not bits or len(bits) < BD_CHAIN_BIT + 66:
        return _undecodable(handle, "empty_or_short_bitstream")
    try:
        return _decode(bits, handle)
    except Exception:  # noqa: BLE001 - malformed variants must not crash
        return _undecodable(handle, "unexpected_bitstream_shape")


def _decode(bits: list[int], handle: str) -> TchDimension2Decode:
    if not header_fingerprint_ok(bits):
        return _undecodable(handle, "tch_header_fingerprint_missing")
    position = BD_CHAIN_BIT
    chain: list[float] = []
    for _ in range(5):  # x, y, f0, rotation, offset
        parsed = read_bitdouble(bits, position)
        if parsed is None:
            return _undecodable(handle, "bd_chain_unreadable")
        value, position = parsed
        chain.append(value)
    x, y, flag0, rotation, offset_mm = chain
    parsed = read_bitdouble(bits, position)
    if parsed is None:
        return _undecodable(handle, "bd_chain_unreadable")
    one_field, position = parsed
    if one_field != 1.0:
        return _undecodable(handle, "layout_marker_bd_not_one")
    if not all(math.isfinite(v) and abs(v) < MAX_COORDINATE for v in (x, y)):
        return _undecodable(handle, "start_point_implausible")
    if not math.isfinite(rotation) or abs(rotation) > 2 * math.pi + 1e-9:
        return _undecodable(handle, "rotation_implausible")
    if not math.isfinite(offset_mm) or abs(offset_mm) > MAX_OFFSET_MM:
        return _undecodable(handle, "offset_implausible")
    if position + 8 > len(bits):
        return _undecodable(handle, "count_byte_missing")
    count = read_uint(bits, position, 8)
    position += 8
    if not 1 <= count <= MAX_VALUE_COUNT:
        return _undecodable(handle, f"value_count_{count}_implausible")
    values: list[float] = []
    for _ in range(count):
        parsed = read_bitdouble(bits, position)
        if parsed is None:
            return _undecodable(handle, "value_bd_unreadable")
        value, position = parsed
        values.append(value)
    kind = _classify_values(values)
    if kind is None:
        return _undecodable(handle, "values_fail_plausibility")
    return TchDimension2Decode(
        handle=handle,
        status="decoded" if kind == "linear" else "provisional",
        kind=kind,
        start=(x, y),
        rotation=rotation,
        offset_mm=offset_mm,
        values=tuple(values),
        reason=None if kind == "linear" else "angular_hypothesis_unverified",
    )


def _classify_values(values: list[float]) -> str | None:
    def clean_mm(v: float) -> bool:
        return (
            math.isfinite(v)
            and VALUE_RANGE_MM[0] <= v <= VALUE_RANGE_MM[1]
            and abs(v - round(v, 2)) <= CLEAN_ABSOLUTE_TOLERANCE
        )

    if all(clean_mm(v) for v in values):
        return "linear"
    if len(values) == 1 and math.isfinite(values[0]) and 0 < values[0] < 2 * math.pi:
        return "angular"
    return None


def _undecodable(handle: str, reason: str) -> TchDimension2Decode:
    return TchDimension2Decode(handle=handle, status="undecodable", reason=reason)
