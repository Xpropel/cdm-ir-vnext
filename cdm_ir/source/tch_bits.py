"""天正 TCH 私有位流公共工具（从 tch_axis 抽取，供全部 TCH 解码器共用）.

libredwg 把天正代理实体导出为 ``UNKNOWN_ENT``，私有数据保留在
``unknown_bits``（十六进制串，MSB-first 位序，有效位数 ``num_unknown_bits``）。
位流为 DWG 位打包格式（R2007+），字段间无自描述边界；这里提供：

- 位流构造与按位读取原语（uint / bytes / RD / BD / BS / TU）；
- ``iter_unknown_records``：按 CLASSES 表把 500+ 动态类型码映射回 dxfname，
  逐个产出指定天正类型的 (handle, unknown_bits, num_unknown_bits)；
- 「干净且孤立 double」扫描（轴号逆向验证过的假值剔除策略，
  详见 docs/tch-axis-label-位流格式.md）。

全部 TCH 类型共有的头部指纹：bit 10 处 RD=出图比例（本样本 100.0）与
bit 17 处 RD=2070.0 相互叠读（64 位窗口重叠，只有其一为真、未标定），
可用作布局版本护栏：两处都读不出有限 double 说明布局已变。
"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any, Iterator, Mapping

MAX_TU_CODE_UNITS = 128


def bits_from_hex(unknown_bits: Any, num_unknown_bits: Any) -> list[int] | None:
    """Hex payload -> MSB-first bit list, truncated to num_unknown_bits."""

    if not isinstance(unknown_bits, str) or not unknown_bits:
        return None
    raw = bytes.fromhex(unknown_bits)
    bits: list[int] = []
    for byte in raw:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    if isinstance(num_unknown_bits, int) and 0 < num_unknown_bits <= len(bits):
        return bits[:num_unknown_bits]
    return bits


def read_uint(bits: list[int], offset: int, width: int) -> int:
    value = 0
    for index in range(width):
        value = (value << 1) | bits[offset + index]
    return value


def read_bytes(bits: list[int], offset: int, count: int) -> bytes:
    return bytes(read_uint(bits, offset + 8 * index, 8) for index in range(count))


def read_double(bits: list[int], offset: int) -> float:
    """RD: 64-bit little-endian IEEE double at an arbitrary bit offset."""

    (value,) = struct.unpack("<d", read_bytes(bits, offset, 8))
    return value


def read_bitdouble(bits: list[int], offset: int) -> tuple[float, int] | None:
    """DWG BD: flag 00 -> RD follows, 01 -> 1.0, 10 -> 0.0, 11 -> invalid."""

    if offset + 2 > len(bits):
        return None
    flag = read_uint(bits, offset, 2)
    if flag == 0:
        if offset + 66 > len(bits):
            return None
        return read_double(bits, offset + 2), offset + 66
    if flag == 1:
        return 1.0, offset + 2
    if flag == 2:
        return 0.0, offset + 2
    return None


def read_bitshort(bits: list[int], offset: int) -> tuple[int, int] | None:
    """DWG BS: flag 00 -> 16-bit LE, 01 -> 8-bit, 10 -> 0, 11 -> 256."""

    if offset + 2 > len(bits):
        return None
    flag = read_uint(bits, offset, 2)
    if flag == 0:
        if offset + 18 > len(bits):
            return None
        raw = read_bytes(bits, offset + 2, 2)
        return raw[0] | (raw[1] << 8), offset + 18
    if flag == 1:
        if offset + 10 > len(bits):
            return None
        return read_uint(bits, offset + 2, 8), offset + 10
    if flag == 2:
        return 0, offset + 2
    return 256, offset + 2


def read_tu_string(bits: list[int], offset: int) -> tuple[str, int] | None:
    """DWG TU: BS code-unit count followed by UTF-16LE code units."""

    header = read_bitshort(bits, offset)
    if header is None:
        return None
    count, position = header
    if count > MAX_TU_CODE_UNITS or position + 16 * count > len(bits):
        return None
    units = read_bytes(bits, position, 2 * count) if count else b""
    try:
        text = units.decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    return text, position + 16 * count


def scan_clean_isolated_doubles(
    bits: list[int],
    *,
    region_end: int | None = None,
    magnitude_range: tuple[float, float] = (1.0, 10_000_000.0),
    absolute_tolerance: float = 1e-6,
) -> list[tuple[int, float]]:
    """「干净且孤立 double」扫描：全位偏移读 RD，保留数值干净（距 0.01mm
    圆整值误差 <= tolerance）且 64 位窗口与其他命中不重叠（剔除错位叠读
    假值）的命中，按位偏移升序返回 (offset, value)。"""

    end = len(bits) if region_end is None else min(region_end, len(bits))
    hits: list[tuple[int, float]] = []
    for offset in range(0, end - 63):
        value = read_double(bits, offset)
        if not math.isfinite(value):
            continue
        magnitude = abs(value)
        if not magnitude_range[0] <= magnitude <= magnitude_range[1]:
            continue
        if abs(value - round(value, 2)) > absolute_tolerance:
            continue
        hits.append((offset, value))
    isolated: list[tuple[int, float]] = []
    for index, (offset, value) in enumerate(hits):
        previous_overlaps = index > 0 and hits[index - 1][0] + 64 > offset
        next_overlaps = index + 1 < len(hits) and offset + 64 > hits[index + 1][0]
        if previous_overlaps or next_overlaps:
            continue
        isolated.append((offset, value))
    return isolated


def format_handle(handle: Any) -> str:
    return (
        f"{handle[2]:X}"
        if isinstance(handle, (list, tuple)) and len(handle) >= 3
        else str(handle)
    )


def iter_unknown_records(
    raw_libredwg_path: str | Path, dxfname: str
) -> Iterator[Mapping[str, Any]]:
    """Yield {handle, unknown_bits, num_unknown_bits} for one TCH dxfname.

    类型码 500+ 是逐文件动态分配的，必须经 CLASSES 表映射，不能写死。
    任何 IO/JSON 问题一律安静地产出空序列（调用方按 undecodable 处理）。
    """

    path = Path(raw_libredwg_path)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    class_names = {
        item.get("number"): str(item.get("dxfname") or "")
        for item in data.get("CLASSES") or []
        if isinstance(item, Mapping)
    }
    for record in data.get("OBJECTS") or []:
        if not isinstance(record, Mapping):
            continue
        if class_names.get(record.get("type")) != dxfname:
            continue
        yield {
            "handle": format_handle(record.get("handle")),
            "unknown_bits": record.get("unknown_bits"),
            "num_unknown_bits": record.get("num_unknown_bits"),
        }


def header_fingerprint_ok(bits: list[int]) -> bool:
    """全 TCH 类型共有头部护栏：bit 10 或 bit 17 处应读出有限、量级
    合理的 double（本样本为出图比例 100.0 / 叠读伴生 2070.0）。"""

    if len(bits) < 17 + 64:
        return False
    for offset in (10, 17):
        value = read_double(bits, offset)
        if math.isfinite(value) and 1e-3 <= abs(value) <= 1e7:
            return True
    return False
