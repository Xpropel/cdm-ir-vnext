"""机电三专业文字形态普查（P8 立法依据，一次性工具，不进流水线）。

读机电项目 CAD-IR 的全部 TEXT/MTEXT，按形态签名聚类：
数字串→N、CJK 串→〈汉〉、其余字符原样保留。输出每专业 TOP 形态、
频次与样例，供立法用。

项目路径只从 ``--project`` 或 ``CDM_IR_SURVEY_PROJECTS`` 读取。
例（Y-7）::

    python tools/survey_mep_text_shapes.py --top 50 \\
      --project electrical=outputs/Y-7-electrical \\
      --project plumbing=outputs/Y-7-plumbing \\
      --project hvac=outputs/Y-7-hvac
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cdm_ir.core.io import iter_jsonl
from cdm_ir.pipeline.context import context_from_output_root
from cdm_ir.spatial.annotation_normalize import normalize_annotation_text

_DIGITS = re.compile(r"\d+")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_SPACES = re.compile(r"\s+")


def shape_of(text: str) -> str:
    shape = _DIGITS.sub("N", text)
    shape = _CJK.sub("〈汉〉", shape)
    return _SPACES.sub(" ", shape).strip()


def iter_texts(output_root: Path):
    ctx = context_from_output_root(output_root, use_llm=False, incremental=False)
    for record in iter_jsonl(Path(ctx.cad_ir_input) / "objects.jsonl"):
        if record.get("dxf") not in {"TEXT", "MTEXT"}:
            continue
        raw = record.get("text")
        if raw is None:
            continue
        value = normalize_annotation_text(str(raw))
        if value:
            yield value


#: 形态 → 语义判定（立法笔记；先普查后立法的“判定”列就从这里出）。
#: 顺序即优先级。判定只描述语义归属，不是词表规则本身。
_JUDGES: tuple[tuple[str, str], ...] = (
    (r"^\\\\AN;", "MTEXT 对齐转义未剥的字；剥净后多为纯数字→距离/标高通道，不进文字标注"),
    (r"^\{\\\\f", "MTEXT 字体转义整段未剥；内容多为详图散字，不立法"),
    (r"《〈汉〉》|GBN-N|GB N-N|\(GBN-N\)", "规范/图集引用，说明区吃字"),
    (r"^N[DSJK]N(-N)?$", "标准图集号（如 04D701-1、15S202），说明区吃字"),
    (r"^(Comments|Sub-Project( No\.)?|Project (No\.|Name|manager)|Designer|"
     r"Checked by|Profession|Approved by|Verified by|Scale|Discipline|Date|"
     r"Drawing (No\.|Title)|Stage|Version No\.|Stamp of .+|DESIGN|Client|"
     r"CERTIFICATE|INSTITUTE|manager)$",
     "图签家具（本院图签英文栏名，跨页重复，家具锁定收走）"),
    (r"^〈汉〉( 〈汉〉)+$", "图签散字（审 定/校 对），家具或表区"),
    (r"[。;；]|^N[、.．]〈汉〉|^〈汉〉[、，,]|^\(〈汉〉\)〈汉〉|^N\)〈汉〉", "说明句/条款，说明区吃字"),
    (r"^〈汉〉[:：]", "小节标题，说明区"),
    (r"^〈汉〉$", "中文词（图名/表头/人名等），按区归属"),
    (r"^DN ?N( ?[xX×]N(\.N)?)?$", "管径注写 DN（GB/T 50106 管径以 DN 表示）→ pipe_diameter"),
    (r"^(De|de|dn|d)N|^ØN|^ΦN|^φN", "管径注写 De/d/Ø（塑料管外径/混凝土管内径/钢管外径）→ pipe_diameter"),
    (r"^(J|W|F|Y|R|X|ZP|K|T|N)L-(N|[A-Z])?$", "立管编号（系统代号+L-编号，GB/T 50106 6.1.5）→ riser_mark"),
    (r"^N ?[xX×] ?N$", "尺寸对（风管/桥架/沟槽 宽x高）→ dimension_pair，只认形态不配几何"),
    (r"(WDZ|YJV|YJY|BYJ|RVS|KVV|BV)[A-Z0-9-]*-N[xX×]N", "电缆/导线规格（型号-芯数x截面-穿管-敷设，GB/T 50786）→ cable_spec"),
    (r"^(WL|WP|WE|WS|WC|N)N$", "回路编号（GB/T 50786 线路标注）→ circuit_mark"),
    (r"^LN$", "相序/回路 L1-L3（GB/T 4026）→ phase_mark（仅 L1..L3）"),
    (r"^N?(AL|ALE|AP|APE|AW|AT|AR|AC)(EN|N)?$", "配电箱/设备位号（GB/T 50786 附录 文字符号）→ panel_mark"),
    (r"^NPDN", "配电箱位号 PD 写法（院内方言）→ panel_mark(dialect)"),
    (r"^(Pn|Pc|Pe|Ic|In|Up|Uc)[=≥≤]", "设备参数注写（Pn=/Ic=…）→ rating_note，不配对"),
    (r"^N(kW|A|mA|V|W|Pa|mm|h)$|^N\.N(kW|A|mA|V|W|Pa|mm|h|MPa)$", "带单位参数值，表格/说明吃字"),
    (r"^[iI]=N", "坡度注写 i=（GB/T 50001）→ slope_mark"),
    (r"^N:N$", "比例字（图签/图名旁）"),
    (r"^N%(%%)?$", "百分数（坡度值/效率），表格居多"),
    (r"^(N|N\.N|-N\.N|\+N\.N)$", "纯数字/标高值→距离、标高通道，文字标注不收"),
    (r"^(√|-|≤|<|>|\(|\)|b|A|W|X|FM|%%U|%%%)$", "单字符/表格记号，不立法"),
    (r"^(GC|KD|BD|H|C)N$", "编码字（GC0912/KD2…出现在图签/详图索引），语义未坐实，不立法"),
)


def judge(shape: str) -> str:
    for pattern, verdict in _JUDGES:
        if re.search(pattern, shape):
            return verdict
    if "〈汉〉" in shape:
        return "中文短语（图签/说明混杂），不立法"
    return "（待判定）"


def _parse_project_specs(values: list[str]) -> dict[str, str]:
    mapped: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise SystemExit(f"--project must be discipline=path, got {raw!r}")
        discipline, path = raw.split("=", 1)
        discipline = discipline.strip()
        path = path.strip()
        if discipline and path:
            mapped[discipline] = path
    return mapped


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=50)
    parser.add_argument("--samples", type=int, default=4)
    parser.add_argument("--doc", type=Path, default=None,
                        help="写 markdown 普查文档的路径")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="discipline=output_root (repeatable). Example: electrical=outputs/Y-7-electrical",
    )
    parser.add_argument(
        "--cad-ir",
        action="append",
        default=[],
        help="Unused here; accepted for argv symmetry with run_pipe_network_dev.py",
    )
    args = parser.parse_args()
    specs = list(args.project)
    if not specs and os.environ.get("CDM_IR_SURVEY_PROJECTS"):
        specs = [item for item in os.environ["CDM_IR_SURVEY_PROJECTS"].split(":") if item]
    projects = _parse_project_specs(specs)
    if not projects:
        raise SystemExit(
            "survey_mep_text_shapes: need --project discipline=path "
            "(example: --project electrical=outputs/Y-7-electrical)"
        )

    root = Path(__file__).resolve().parents[1]
    lines: list[str] = []
    for discipline, rel in projects.items():
        counts: Counter[str] = Counter()
        samples: dict[str, list[str]] = defaultdict(list)
        total = 0
        for value in iter_texts(root / rel):
            total += 1
            shape = shape_of(value)
            counts[shape] += 1
            bucket = samples[shape]
            if len(bucket) < args.samples and value not in bucket:
                bucket.append(value)
        lines.append(f"\n## {discipline}（{rel}，TEXT/MTEXT 共 {total} 条，"
                     f"形态 {len(counts)} 种，TOP{args.top}）\n")
        lines.append("| # | 形态 | 条数 | 样例 | 判定 |")
        lines.append("|---|---|---|---|---|")
        for index, (shape, count) in enumerate(counts.most_common(args.top), 1):
            sample = "、".join(
                item.replace("|", "\\|").replace("\\", "\\\\")
                for item in samples[shape]
            )
            cell = shape.replace("|", "\\|")
            lines.append(
                f"| {index} | `{cell}` | {count} | {sample} | {judge(shape)} |"
            )
    text = "\n".join(lines)
    if args.doc:
        args.doc.write_text(text + "\n", encoding="utf-8")
        print(f"written: {args.doc}")
    else:
        print(text)


if __name__ == "__main__":
    main()
