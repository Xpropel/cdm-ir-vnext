"""TCH_NORTHTHUMB (TDbSymbNorthThumb) 私有位流解码器（指北针→项目朝向）.

逆向标定样本：测试图（97f4e618fb65）唯一实例 5A136（691 位）。单实例
无跨实例对齐与几何锚点可用，全部结果按 provisional 输出（不升级）。
详见 docs/tch-northtumb-arrow-位流格式.md。

已标定布局（位偏移）：

- bit 94 / 158：圆心 (x, y)，裸 RD×2（无 BD 标志；落在 F01 图框内，
  紧邻角度标注 5A138——见下方互证）；
- bit 222 起 BD 链：圆半径（样本 12.0，纸面 mm，直径 24 合国标指北针）
  → 指北方向角 north_angle（弧度，样本 0.5331743）→ 未定名（样本 5.0，
  疑似箭尾宽）→ 未定名（样本 1.0，用作布局护栏）。

互证（间接）：north_angle 0.5331743 + 邻旁 TCH_DIMENSION2 角度标注
5A138 的值 1.0376220 恰为 π/2（<1e-14），且 5A138 的标注方向角
2.1039706 = π/2 + north_angle——两类独立解码互相咬合，但因无第三方
真值（图面未见北向文字），维持 provisional。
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
    read_double,
)

TCH_NORTHTHUMB_DXF_NAME = "TCH_NORTHTHUMB"
CENTER_X_BIT = 94
CENTER_Y_BIT = 158
BD_CHAIN_BIT = 222
RADIUS_RANGE_MM = (1.0, 1000.0)
MAX_COORDINATE = 1e9


@dataclass(frozen=True)
class TchNorthThumbDecode:
    """One TCH_NORTHTHUMB record decoded (provisional) or refused."""

    handle: str
    status: str
    center: tuple[float, float] | None = None
    radius_mm: float | None = None
    north_angle: float | None = None
    reason: str | None = None


def decode_north_thumbs(raw_libredwg_path: str | Path) -> list[TchNorthThumbDecode]:
    return [
        decode_unknown_bits(
            record["unknown_bits"],
            record["num_unknown_bits"],
            handle=record["handle"],
        )
        for record in iter_unknown_records(raw_libredwg_path, TCH_NORTHTHUMB_DXF_NAME)
    ]


def decode_unknown_bits(
    unknown_bits: Any,
    num_unknown_bits: Any,
    *,
    handle: str,
) -> TchNorthThumbDecode:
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


def _decode(bits: list[int], handle: str) -> TchNorthThumbDecode:
    if not header_fingerprint_ok(bits):
        return _undecodable(handle, "tch_header_fingerprint_missing")
    x = read_double(bits, CENTER_X_BIT)
    y = read_double(bits, CENTER_Y_BIT)
    if not all(math.isfinite(v) and abs(v) < MAX_COORDINATE for v in (x, y)):
        return _undecodable(handle, "center_implausible")
    position = BD_CHAIN_BIT
    chain: list[float] = []
    for _ in range(4):  # radius, north_angle, unnamed, layout_marker
        parsed = read_bitdouble(bits, position)
        if parsed is None:
            return _undecodable(handle, "bd_chain_unreadable")
        value, position = parsed
        chain.append(value)
    radius_mm, north_angle, _unnamed, marker = chain
    if marker != 1.0:
        return _undecodable(handle, "layout_marker_bd_not_one")
    if not RADIUS_RANGE_MM[0] <= radius_mm <= RADIUS_RANGE_MM[1]:
        return _undecodable(handle, "radius_implausible")
    if not math.isfinite(north_angle) or not -2 * math.pi <= north_angle <= 2 * math.pi:
        return _undecodable(handle, "north_angle_implausible")
    return TchNorthThumbDecode(
        handle=handle,
        status="provisional",
        center=(x, y),
        radius_mm=radius_mm,
        north_angle=north_angle,
        reason="single_sample_no_anchor_cross_check",
    )


def _undecodable(handle: str, reason: str) -> TchNorthThumbDecode:
    return TchNorthThumbDecode(handle=handle, status="undecodable", reason=reason)
