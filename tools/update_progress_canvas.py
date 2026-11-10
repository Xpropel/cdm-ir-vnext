"""Patch the VueFlow progress canvas with the 2026-08-15 production snapshot."""

from __future__ import annotations

import argparse
import json
import os
from copy import deepcopy
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
DEFAULT_DOC_DEST = REPO / "docs" / "cad-ir-hierarchical-progress-laid-out-2026-08-15.json"
NOW = "2026-08-15T00:20:00Z"


def node(
    node_id: str,
    *,
    x: float,
    y: float,
    title: str,
    description: str,
    kind: str,
    status: str,
    progress: int,
    problem: str = "",
    dependencies: str = "",
    width: int = 320,
    height: int = 180,
) -> dict:
    return {
        "id": node_id,
        "type": "progress",
        "position": {"x": x, "y": y},
        "width": width,
        "height": height,
        "data": {
            "title": title,
            "description": description,
            "kind": kind,
            "status": status,
            "owner": "",
            "progress": progress,
            "problem": problem,
            "dependencies": dependencies,
            "updatedAt": NOW,
        },
    }


def edge(edge_id: str, source: str, target: str) -> dict:
    return {
        "id": edge_id,
        "source": source,
        "target": target,
        "type": "smoothstep",
        "label": "",
    }


UPDATES: dict[str, dict] = {
    "architecture": {
        "title": "CDM-IR 全景：L0–L8 分层编译链",
        "description": "双通道读图已落地：文字通道（LLM 整理条款/表格/基准/平法/作用域）+ 图形通道（确定性几何）。测试图 L0–L8 于 2026-08-14 五路并行全量重建收口（1007.5s）。柱三维已出 GLB；梁/板/墙对象与交换格式仍未贯通。",
        "status": "doing",
        "progress": 90,
        "problem": "梁、板、墙尚未进入 L6；桩/承台仍缺厚度与桩端标高，基础 GLB 为 0；存储 M-C（payload 入库）与 LLMTaskRunner 抽取按共识延后。",
        "dependencies": "项目根目录：仓库根目录",
    },
    "recognition": {
        "title": "L4–L6 构件理解总览",
        "description": "柱、桩、承台已贯通 Candidate→Assertion→L6。8 个柱编号全部 chosen；柱 8 个 GLB 节点已生成。梁/板仅有观察与闭环拼合探底，墙和洞口仍无对象闭环。",
        "status": "doing",
        "progress": 78,
        "problem": "梁、板、墙缺少 Candidate→Assertion→L6→L7 链路；承台/桩竖向参数仍不完整。",
        "dependencies": "L2 文档图、L3 空间骨架、L4 观察、L5 属性解析、knowledge 作用域绑定",
    },
    "reconstruction": {
        "title": "L7 参数化几何与交换输出",
        "description": "Profile 4、Placement 29、ParametricGeometry 29、BuildingDSL 29 已生成；columns.glb 含 8 个柱节点。桩 14 / 承台 7 仍为 parameters_incomplete，基础 GLB 为 0。IFC/BRep/STEP 未做。",
        "status": "doing",
        "progress": 72,
        "problem": "21 个基础对象缺桩长/桩端/承台厚度等竖向参数，故不实体化基础 GLB。",
        "dependencies": "L6 建筑对象、可靠底顶标高、构件高度或长度证据",
    },
    "l2-document-graph": {
        "title": "L2 图纸目录、图框、切页与图签",
        "description": "12 页 Sheet/TitleBlock、16 View、46 Region、12 Table、488 单元格、1,507 Annotation。S0 四策略图框 12/12，目录闸门对齐；切页后图签阶梯补 96 个空缺扩展字段（工程名称/建设单位等），目录定标 12/12。",
        "status": "doing",
        "progress": 96,
        "problem": "多布局、多套图签模板、续表和跨样本泛化尚未实际运行。",
        "dependencies": "L1 Typed Source Facts、sheet-packages、title_block_ladder",
    },
    "l3-spatial-backbone": {
        "title": "L3 建筑、楼层、轴网与视图坐标",
        "description": "1 Building、4 Level（含桩顶 -1.65m）、3 LevelAlias、1 Storey、轴网 1/2/3/4 与 A/B 均为 evidenced_direct。DRAWINGINDEX 轴号圈二次互证通过；DIMENSION2 尺寸互证 corroborated；指北针 30.55° 写入 CoordinateFrame（provisional）。",
        "status": "doing",
        "progress": 92,
        "problem": "ViewPlacement 已解析 F01/F02/W01/B01；S01 仍未进共享轴网解。指北针无第三方真值，维持 provisional。",
        "dependencies": "L2 Sheet/View、TCH_AXIS_LABEL / DRAWINGINDEX / DIMENSION2 / NORTHTHUMB 解码",
    },
    "l4-observations": {
        "title": "L4 观察、表格字段与构件候选",
        "description": "12 条图纸观察、12 条表格观察、488 条字段观察、29 个 CandidateGroup（柱 8 / 桩 14 / 承台 7）、8 条 LabelAssignment 全部 chosen。图页分类与标高解析已走正式 LLM。",
        "status": "doing",
        "progress": 80,
        "problem": "梁、板仍停在图纸级观察；引线/复杂块关系未系统物化。DIMENSION2 已作轴距互证，但尚未建成通用尺寸关系图。",
        "dependencies": "L2 View/Region/Table、L3 坐标与轴网、knowledge 结构化表",
    },
    "l5-assertion-resolution": {
        "title": "L5 证据、断言、冲突与属性选择",
        "description": "573 Evidence、1,402 Assertion、13 Conflict、1,367 PropertySelection。作用域绑定 165 条规则中 62 条落地，发出 1,095 条 rule_applies 断言。",
        "status": "doing",
        "progress": 95,
        "problem": "HumanDecision 仍为 0；39 条规则无匹配对象（梁/板/墙尚未识别，属实）；8 条两次采样不一致未绑。",
        "dependencies": "L4 Observation/Candidate、notes_rules、scope_bindings",
    },
    "l6-building-model": {
        "title": "L6 建筑对象与跨图融合",
        "description": "42 个建筑对象：ColumnType 3、ColumnRun 8、ColumnDesignSegment 8、PileInstance 14、PileCapInstance 7 及类型。完整度 complete 17、conflict 2、provisional_parameters_incomplete 23。",
        "status": "doing",
        "progress": 78,
        "problem": "梁、板、墙尚未进入 L6；23 个基础对象竖向参数仍不完整。",
        "dependencies": "L5 PropertySelection、L3 轴网位置、桩顶/基础顶标高",
    },
    "column-loop": {
        "title": "柱体系端到端闭环",
        "description": "8 个柱编号确定性归位（chosen）；基础顶 -0.700m、屋面 8.400m 已解析；ColumnType/Run/Segment、参数化记录与 columns.glb（8 节点）已贯通。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "L2–L7 主链、柱号与截面表、resolve_level_elevation",
    },
    "foundation-loop": {
        "title": "桩与承台对象闭环",
        "description": "14 个 PileInstance、7 个 PileCapInstance、类型、绑定与对象卡片已在。桩顶标高 -1.65m 已由 ensure_pile_top_levels 写入；承台轮廓 7/7 经 edgeminer 重拼。",
        "status": "doing",
        "progress": 72,
        "problem": "桩长、桩端标高、承台厚度仍缺，21 个基础对象 parameters_incomplete，foundation GLB 为 0。",
        "dependencies": "F01/F02 观察、桩表结构化、桩顶标高、loops.py",
    },
    "l8-context-query": {
        "title": "L8 对象卡、证据卡、ContextPack 与查询",
        "description": "116 张对象卡片、573 张 EvidenceCard、22 类查询入口。正式构建已调用 classify_sheet_observation_set 与 resolve_level_elevation。",
        "status": "doing",
        "progress": 90,
        "problem": "尚未覆盖规划中的全部工程问题；自然语言问答仍是受控任务，不是开放聊天。",
        "dependencies": "L2 文档对象、L5 解析结果、L6 建筑对象、L7 几何引用",
    },
    "reference-store": {
        "title": "引用索引、增量指纹与 SQLite 项目库",
        "description": "当前库 70,402,048 字节：133,194 个索引对象、93,140 个定位器、217,775 条关系。LLM SQLite 缓存含采样序号；层级指纹增量二次构建可 17/17 reuse。M-C payload 入库未做。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "L0–L8 canonical JSONL、cdm_ir/llm/cache.py、pipeline/incremental.py",
    },
    "llm-boundary": {
        "title": "LLM 按具体语义任务使用",
        "description": "几何、坐标、边界、Handle、表格网格和引用由程序处理。LLM 只做有界文字语义：基准、表格、条款、平法、作用域、标高、图页分类；输出过原文逐字防伪。最多 5 路并发。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "Codex CLI gpt-5.6-sol reasoning=high；LLMProvider.complete_many",
    },
    "llm-semantic-task": {
        "title": "文字通道语义任务（已接入主管线）",
        "description": "正式构建已跑：extract_project_datums（9 字段）、parse_schedule_table（3 表）、extract_notes_rules（175/175，校验 165）、parse_pingfa_annotation（41 条，主链 9/9）、bind_scope_to_objects（18 次调用）、resolve_level_elevation、classify_sheet_observation_set。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "reading orchestrator S0–S2b、knowledge/、LLM 缓存",
    },
    "issue-label-ambiguity": {
        "title": "柱编号绑定歧义（已解）",
        "description": "修复 text/text_value 读取后，8 个歧义标签全部确定性归位为 chosen；propose_label_assignment 在本图不再需要（eligible=0）。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "cdm_ir/observations/candidates.py、labels.py",
    },
    "issue-vertical-parameters": {
        "title": "竖向参数：柱已解、基础仍缺",
        "description": "基础顶 -0.700m、屋面 8.400m、桩顶 -1.65m 已解析，柱 8 段可实体化。桩长/桩端/承台厚度仍缺，21 个基础对象不补造高度。",
        "status": "doing",
        "progress": 65,
        "problem": "基础详图未提供可统一解释的桩端标高与承台厚度，故 foundation GLB 保持 0。",
        "dependencies": "levels.py、ensure_pile_top_levels、桩表结构化",
    },
    "beam-slab-wall": {
        "title": "梁、板、墙与洞口扩展",
        "description": "梁/板已有图纸级 Observation；平法梁标注 41 条已解读（主链 9/9）；edgeminer 承台 7/7、B01 板胞 6 个。墙/洞口与梁板 L6 对象仍未做。",
        "status": "todo",
        "progress": 28,
        "problem": "梁端支承、板边界闭合、墙线网络比当前矩形柱识别复杂；按共识延后。",
        "dependencies": "loops.py、rebar_notation、先稳定柱/基础公共接口",
    },
    "ifc-exchange": {
        "title": "IFC/BRep/STEP/GLB 交换适配",
        "description": "柱 GLB 已出（8 节点）。IFC、BRep、STEP 仍未实现；基础对象因竖向参数不足不进入交换。",
        "status": "todo",
        "progress": 18,
        "problem": "应先获得完整且可追溯的参数化对象，避免把不确定二维观察直接固化为交换模型。",
        "dependencies": "L7 完整参数、选定 IfcOpenShell 或 build123d 路线",
    },
    "production-build": {
        "title": "测试图 L0–L8 正式生产构建",
        "description": "2026-08-14 以 use_llm=True、incremental=False、最多 5 路 Codex 重跑 outputs/测试图/，1007.5s 收口。图签阶梯 96 字段、天正互证、作用域 1,095 条绑定均已落盘。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "build_project、LLM 缓存、/tmp/rebuild-parallel-0814.log",
    },
    "detail-note-rules": {
        "title": "L2.6 / S2 说明条款提取",
        "description": "459 条说明项中筛选 175 条候选，全部送 LLM；校验通过 165 条规则（scope/subject/requirement/value_text 原文护栏）。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "cdm_ir/reading/notes.py、knowledge/notes_rules.json",
    },
    "issue-note-scope": {
        "title": "困难：条款作用域绑定未覆盖梁板墙",
        "description": "bind_scope_to_objects 已接入：165 条规则 → 62 条绑定、1,095 条 rule_applies；56 条非构件范围、8 条两次采样不一致如实不绑。",
        "status": "doing",
        "progress": 70,
        "problem": "39 条规则无匹配对象，因为当前可绑定对象只有柱 8 / 桩 14 / 承台 7。",
        "dependencies": "scope_binding.py、L5 两阶段断言重发",
    },
    "detail-level-storey": {
        "title": "L3.2 Level、Alias 与 Storey",
        "description": "层高表结构化后确定性推导层标高；LLM 解析基础顶 -0.700m、屋面 8.400m；桩顶 -1.65m 由桩表接入。4 个 Level、3 个 Alias，未解析语义标高 0。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "observations/levels.py、structured storey_table、ensure_pile_top_levels",
    },
    "detail-grid-system": {
        "title": "L3.3 轴网系统（TCH 双证据）",
        "description": "TCH_AXIS_LABEL 位流解出 1/2/3/4 与 A/B，evidenced_direct。DRAWINGINDEX 轴号圈按标签合并两端后二次互证 secondary_agrees=true。轴距 4200/6100/11960。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "tch_axis.py、tch_drawingindex.py、spatial/grids.py",
    },
    "detail-view-placement": {
        "title": "L3.4 ViewPlacement 与坐标转换",
        "description": "12 个 ViewPlacement 已物化；共享轴网解出 F01/F02/W01/B01。指北针 30.55° 挂到 CoordinateFrame。",
        "status": "doing",
        "progress": 80,
        "problem": "S01 未进入共享轴网解；指北针维持 provisional。",
        "dependencies": "L3 轴网、TCH_NORTHTHUMB",
    },
    "issue-level-baseline": {
        "title": "语义标高数值基准（已解）",
        "description": "±0.000 对应绝对高程 2.800m，高程系统 85高程。基础顶、屋面、桩顶均已有相对标高，不再把“基础顶”当作 0。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "extract_project_datums、resolve_level_elevation",
    },
    "detail-beam-slab-observations": {
        "title": "L4.6 梁板观察与闭环拼合",
        "description": "梁/板仍是图纸级 Observation。edgeminer 承台 7/7 重拼、B01 板 6 个板胞；平法梁标注已解读但未生成梁对象。",
        "status": "doing",
        "progress": 45,
        "problem": "未形成梁/板 CandidateGroup 与 L6 对象。",
        "dependencies": "spatial/loops.py、reading/rebar_notation.py",
    },
    "detail-dimension-leader-relations": {
        "title": "L4.7 尺寸互证（DIMENSION2）",
        "description": "TCH_DIMENSION2 线性标注已解码并与轴距互证，状态 corroborated。引线、复杂块关系仍未建成通用关系图。",
        "status": "doing",
        "progress": 55,
        "problem": "MLEADER / 引线 / 复杂块尚未系统物化。",
        "dependencies": "tch_dimension.py、grids._dimension_corroboration",
    },
    "detail-object-completeness": {
        "title": "L6.5 对象完整度状态",
        "description": "complete 17、conflict 2、provisional_parameters_incomplete 23。柱段因标高闭合升为 complete；基础对象仍缺竖向参数。",
        "status": "doing",
        "progress": 70,
        "problem": "23 个基础对象不补造缺失参数。",
        "dependencies": "L6 completeness 统计、竖向参数证据",
    },
    "detail-glb-artifact": {
        "title": "L7.5 GLB 实体输出",
        "description": "geometry/columns.glb 已生成，8 个柱节点。桩/承台因 parameters_incomplete 不输出实体。",
        "status": "doing",
        "progress": 70,
        "problem": "foundation_glb_nodes=0。",
        "dependencies": "L7 ParametricGeometry、可靠竖向范围",
    },
    "detail-production-llm": {
        "title": "L8.6 正式构建中的 LLM 语义调用",
        "description": "主管线 use_llm=True。complete_many 最多 5 路；缓存键含 sample_index。作用域绑定 18 次、平法 6 次、条款 6 次、表格 3 次、基准 1 次均在生产构建中真实发生。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "LLMProvider、reading orchestrator、pipeline/project.py",
    },
    "issue-source-opaque": {
        "title": "困难：不透明对象（TCH 已开四类）",
        "description": "TCH_AXIS_LABEL / DRAWINGINDEX / DIMENSION2 / NORTHTHUMB 位流已解码并接入主管线。ARROW 如实 undecodable。其余代理图形仍走 ProxyGraphic 兜底评估。",
        "status": "doing",
        "progress": 80,
        "problem": "ARROW 与未覆盖的私有对象仍不透明；本图 DRAWINGINDEX 被天正用作轴号圈，跨页索引字段全空。",
        "dependencies": "cdm_ir/source/tch_*.py",
    },
    "detail-llm-provider": {
        "title": "L8.5 LLMProvider（high，5 路）",
        "description": "本地 Codex gpt-5.6-sol、reasoning=high。complete_many 保序并发，进程级信号量 5；缓存命中不占槽。SQLite 缓存线程安全。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "cdm_ir/llm/provider.py、cache.py",
    },
    "detail-relation-graph": {
        "title": "存储 2：关系图",
        "description": "已索引 217,775 条关系。派生关系按需视图化，不再三重物化；独立验证根约 307MB（相对旧 559MB 省 45%）。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "docs/06-存储结构重设计.md、W18",
    },
    "detail-project-sqlite": {
        "title": "存储 3：project.sqlite",
        "description": "70,402,048 字节引用库：133,194 索引对象、93,140 定位器。JSONL 载荷不重复入库。M-C（payload 进 SQLite）未做。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "cdm_ir/storage/、docs/07-数据入库约定.md",
    },
    "detail-single-entrypoint": {
        "title": "集成：单入口 L0–L8 构建",
        "description": "build_project 串联双解析器、切页后图签阶梯、文字通道、天正消费、两阶段作用域绑定、索引与项目库。支持 incremental 指纹跳过。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "cdm_ir/pipeline/project.py",
    },
    "detail-sheet-titleblock": {
        "title": "L2.2 Sheet 与图签物化",
        "description": "属性块直读图号/图名/比例 12/12。切页后阶梯只补空缺：每页另得工程名称、建设单位、子项、工程编号、专业、阶段、版次、日期。",
        "status": "done",
        "progress": 100,
        "problem": "",
        "dependencies": "documents/builder.py、title_block_ladder.py",
    },
}


NEW_NODES = [
    node(
        "dual-channel-architecture",
        x=40,
        y=800,
        title="决策：双通道读图（W02）",
        description="按人类工程师习惯：文字通道 LLM 整理语义，图形通道确定性计算。协奏器 S0 编目 → S1 立基准 → S2 表格/条款 → S2b 平法 → S3–S6 交给 L3–L8。",
        kind="decision",
        status="done",
        progress=100,
        dependencies="docs/03-双通道读图总体架构.md、reading/orchestrator.py",
    ),
    node(
        "reading-knowledge",
        x=2260,
        y=400,
        title="Knowledge：文字通道产物",
        description="knowledge/ 已落盘 project_datums、structured_tables、notes_rules、rebar-notation、scope_bindings、reading_trace。正式构建 llm_call_total=16（不含作用域 18 次，作用域在 L5 阶段）。",
        kind="module",
        status="done",
        progress=100,
        dependencies="run_reading_stages、outputs/测试图/knowledge/",
    ),
    node(
        "detail-s0-frames",
        x=3160,
        y=605,
        title="S0 图框识别与目录闸门（W04）",
        description="四策略并联：属性块 / 标准矩形 / 布局空间 / LLM 仲裁，IoU 去重。12 页图框全部识别，目录核对 12/12。矩形检测已去短碎线并建竖线索引。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="documents/frames.py、reconciliation.py",
    ),
    node(
        "detail-sheet-packages",
        x=3620,
        y=605,
        title="S0/L2 单页内容包（W05）",
        description="12 页物理切页，实体覆盖率达标；bbox_sheet_mm 页内毫米坐标。跨页图签阶梯消费这些内容包。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="documents/partition.py、outputs/测试图/sheet-packages/",
    ),
    node(
        "detail-title-block-ladder",
        x=4080,
        y=865,
        title="图签识别证据阶梯（W16/W19/W17）",
        description="①属性块直读 ②跨页结构交集 ③单页形状指纹 ④LLM 归位。主管线切页后 apply_ladder_to_documents：核心三项不覆盖，12 页共补 96 个扩展字段，目录定标 12/12。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="title_block_ladder.py、sheet-packages、source_records.jsonl",
    ),
    node(
        "detail-project-datums",
        x=1800,
        y=140,
        title="S1 工程基准 extract_project_datums",
        description="9 个字段已解析：85高程、±0.000=2.800m、设计年限、安全等级、抗震、结构类型、基础形式、嵌固部位等。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="reading/datums.py、knowledge/project_datums.json",
    ),
    node(
        "detail-structured-tables",
        x=1800,
        y=400,
        title="S2 表格结构化 parse_schedule_table",
        description="层高表 / 柱表 / 桩表 / 混凝土等级表已分类并结构化。层高表接入 Level 推导；桩表提供桩顶相对标高。分类表可 5 路并行解析。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="reading/schedules.py",
    ),
    node(
        "detail-pingfa",
        x=1800,
        y=660,
        title="S2b 平法标注解读（W08）",
        description="41 条候选：主链 9/9，逐字数字校验 40/40，跨表 15/15 无冲突。当前重建反向重组 37/40。知识卡 + 三道防伪。",
        kind="feature",
        status="done",
        progress=95,
        problem="3 条 reconstruction_mismatch、1 条 sampling_disagreement，如实保留。",
        dependencies="reading/rebar_notation.py、knowledge_cards/平法-梁.md",
    ),
    node(
        "detail-scope-binding",
        x=5000,
        y=40,
        title="S2+ 条款作用域绑定（W17）",
        description="两次采样一致才绑定。165 规则 → 62 绑定 → 1,095 条 rule_applies 断言。L5 先建断言图、绑定后再重建一次。18 次 LLM 五路并发。",
        kind="feature",
        status="done",
        progress=90,
        problem="39 条等待梁/板/墙对象；8 条采样不一致。",
        dependencies="reading/scope_binding.py、assertions/builder.py",
    ),
    node(
        "detail-llm-parallel",
        x=4080,
        y=40,
        title="LLM 五路并行（W20）",
        description="complete_many + BoundedSemaphore(5)。条款批次、平法（批次×采样）、作用域（采样×批次）、标高双采样并行；S1/S2 三任务同时发。缓存命中不占槽。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="llm/provider.py MAX_CONCURRENT_INVOCATIONS=5",
    ),
    node(
        "detail-llm-cache",
        x=5471,
        y=1322,
        title="存储：LLM 结果缓存（W18）",
        description="SQLite 缓存，键含 prompt + schema + model + sample_index，两次采样不会坍缩。事件日志线程安全。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="cdm_ir/llm/cache.py",
    ),
    node(
        "detail-incremental",
        x=5920,
        y=1322,
        title="存储：层级指纹增量（W18）",
        description="每阶段指纹 = 代码 + 输入哈希 + 参数。命中则 reuse。无 LLM 二次构建曾测 0.2s（17/17）。本次为验收强制 incremental=False。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="pipeline/incremental.py、build-state.json",
    ),
    node(
        "issue-storage-mc",
        x=6840,
        y=1062,
        title="延后：存储 M-C payload 入库",
        description="M-A 缓存+增量、M-B 派生层视图化已做。M-C 把 JSONL payload 升格为 SQLite 单一事实源，19 个读者需适配，按共识不做。",
        kind="issue",
        status="todo",
        progress=0,
        problem="最高风险迁移，需 iter_layer 适配 + 逐行 diff 对账。",
        dependencies="docs/06-存储结构重设计.md",
    ),
    node(
        "issue-llmtaskrunner",
        x=1340,
        y=70,
        title="延后：LLMTaskRunner 抽取",
        description="架构审查：约 9 个调用点样板重复、防伪命名已漂移。建议抽统一任务运行器。未做，不影响当前五路并行。",
        kind="issue",
        status="todo",
        progress=0,
        dependencies="docs/05-架构审查报告.md",
    ),
    node(
        "detail-tch-axis",
        x=2700,
        y=4044,
        title="天正 TCH_AXIS_LABEL（W07）",
        description="MSB-first 位打包，RD/BD/TU 扫描。6 个轴号 evidenced_direct，免除视觉兜底。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="source/tch_axis.py、docs/tch-axis-label-位流格式.md",
    ),
    node(
        "detail-tch-drawingindex",
        x=2700,
        y=4304,
        title="天正 DRAWINGINDEX 轴号圈（W15/W19）",
        description="48/48 全解。本图被用作轴号圈（1/2/3/4/A/B），目标图号字段全空。按标签合并两端后与轴距互证，升级四页轴号。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="source/tch_drawingindex.py、grids._tch_drawingindex_label_upgrades",
    ),
    node(
        "detail-tch-dimension",
        x=3160,
        y=4044,
        title="天正 DIMENSION2 尺寸（W15/W19）",
        description="线性标注与轴距 4200/6100/11960 互证，主管线 dimension_corroboration_status=corroborated。1 个角度标注 provisional。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="source/tch_dimension.py",
    ),
    node(
        "detail-tch-north",
        x=3160,
        y=4304,
        title="天正指北针 NORTHTHUMB（W15/W19）",
        description="解出 30.55°，写入 CoordinateFrame.north_orientation。无第三方真值，evidence_state=provisional_decode。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="source/tch_north.py、observations/builder.py",
    ),
    node(
        "issue-tch-arrow",
        x=2700,
        y=4564,
        title="天正 ARROW：如实不可解码",
        description="开荒结论：ARROW 位流 undecodable，失败路径留档，不编造语义。",
        kind="issue",
        status="todo",
        progress=10,
        problem="无稳定互证，保持未解码。",
        dependencies="outputs/tch-开荒/exploration_log.md",
    ),
    node(
        "detail-edgeminer-loops",
        x=4080,
        y=3855,
        title="图形通道：edgeminer 闭环拼合（W10）",
        description="从线段汤拼闭合回路。承台 7/7，B01 板 6 个板胞。需线段打断、最小面积过滤；稠密网络要预过滤。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="spatial/loops.py、docs/04-外部项目借鉴评估.md",
    ),
    node(
        "detail-rect-hotspot",
        x=3160,
        y=865,
        title="图框矩形检测加速（W19）",
        description="_rects_from_lines 丢掉短于 200mm 的碎线，竖线按 x 建索引。图签 200 条碎线不再形成假矩形。原热点约占无 LLM 构建 72% 时间。",
        kind="feature",
        status="done",
        progress=100,
        dependencies="documents/frames.py、tests/test_rects_from_lines.py",
    ),
]


NEW_EDGES = [
    edge("e-architecture-dual", "architecture", "dual-channel-architecture"),
    edge("e-dual-reading", "dual-channel-architecture", "reading-knowledge"),
    edge("e-dual-llm", "dual-channel-architecture", "llm-boundary"),
    edge("e-l2-reading", "l2-document-graph", "reading-knowledge"),
    edge("e-reading-datums", "reading-knowledge", "detail-project-datums"),
    edge("e-reading-tables", "reading-knowledge", "detail-structured-tables"),
    edge("e-reading-notes", "reading-knowledge", "detail-note-rules"),
    edge("e-reading-pingfa", "reading-knowledge", "detail-pingfa"),
    edge("e-tables-pingfa", "detail-structured-tables", "detail-pingfa"),
    edge("e-notes-scope", "detail-note-rules", "detail-scope-binding"),
    edge("e-scope-issue", "detail-scope-binding", "issue-note-scope"),
    edge("e-scope-l5", "detail-scope-binding", "l5-assertion-resolution"),
    edge("e-l2-frames", "l2-document-graph", "detail-s0-frames"),
    edge("e-frames-packages", "detail-s0-frames", "detail-sheet-packages"),
    edge("e-frames-rect", "detail-s0-frames", "detail-rect-hotspot"),
    edge("e-packages-ladder", "detail-sheet-packages", "detail-title-block-ladder"),
    edge("e-titleblock-ladder", "detail-sheet-titleblock", "detail-title-block-ladder"),
    edge("e-ladder-l2", "detail-title-block-ladder", "llm-semantic-task"),
    edge("e-llm-parallel", "detail-llm-provider", "detail-llm-parallel"),
    edge("e-parallel-tasks", "detail-llm-parallel", "llm-semantic-task"),
    edge("e-parallel-scope", "detail-llm-parallel", "detail-scope-binding"),
    edge("e-provider-runner", "detail-llm-provider", "issue-llmtaskrunner"),
    edge("e-llm-cache", "detail-llm-provider", "detail-llm-cache"),
    edge("e-cache-store", "detail-llm-cache", "reference-store"),
    edge("e-store-incremental", "reference-store", "detail-incremental"),
    edge("e-sqlite-mc", "detail-project-sqlite", "issue-storage-mc"),
    edge("e-opaque-axis", "issue-source-opaque", "detail-tch-axis"),
    edge("e-axis-drawingindex", "detail-tch-axis", "detail-tch-drawingindex"),
    edge("e-opaque-dim", "issue-source-opaque", "detail-tch-dimension"),
    edge("e-opaque-north", "issue-source-opaque", "detail-tch-north"),
    edge("e-opaque-arrow", "issue-source-opaque", "issue-tch-arrow"),
    edge("e-axis-grid", "detail-tch-axis", "detail-grid-system"),
    edge("e-drawingindex-grid", "detail-tch-drawingindex", "detail-grid-system"),
    edge("e-dim-grid", "detail-tch-dimension", "detail-grid-system"),
    edge("e-dim-l4", "detail-tch-dimension", "detail-dimension-leader-relations"),
    edge("e-north-view", "detail-tch-north", "detail-view-placement"),
    edge("e-north-l3", "detail-tch-north", "l3-spatial-backbone"),
    edge("e-loops-beamobs", "detail-edgeminer-loops", "detail-beam-slab-observations"),
    edge("e-loops-foundation", "detail-edgeminer-loops", "foundation-loop"),
    edge("e-loops-beam", "detail-edgeminer-loops", "beam-slab-wall"),
    edge("e-datums-levels", "detail-project-datums", "detail-level-storey"),
    edge("e-tables-levels", "detail-structured-tables", "detail-level-storey"),
    edge("e-pingfa-beam", "detail-pingfa", "beam-slab-wall"),
]


def apply_updates(doc: dict) -> dict:
    by_id = {item["id"]: item for item in doc["nodes"]}
    for node_id, patch in UPDATES.items():
        item = by_id[node_id]
        item["data"].update(patch)
        item["data"]["updatedAt"] = NOW
        item["data"].setdefault("owner", "")

    existing = {item["id"]: item for item in doc["nodes"]}
    for item in NEW_NODES:
        if item["id"] in existing:
            existing[item["id"]]["position"] = item["position"]
            existing[item["id"]]["data"] = item["data"]
            existing[item["id"]]["width"] = item["width"]
            existing[item["id"]]["height"] = item["height"]
        else:
            doc["nodes"].append(item)

    existing_edges = {item["id"] for item in doc["edges"]}
    for item in NEW_EDGES:
        if item["id"] not in existing_edges:
            doc["edges"].append(item)
    return doc


def _paths_from_env_or_argv(argv: list[str] | None = None) -> tuple[Path, list[Path]]:
    parser = argparse.ArgumentParser(description="Patch the VueFlow progress canvas snapshot.")
    parser.add_argument("--src", type=Path, default=os.environ.get("CDM_IR_PROGRESS_SRC"))
    parser.add_argument(
        "--dest",
        action="append",
        type=Path,
        dest="dests",
        help="Repeatable. Also reads CDM_IR_PROGRESS_DESTS (colon-separated).",
    )
    args = parser.parse_args(argv)
    src = args.src
    if src is None:
        raise SystemExit("set CDM_IR_PROGRESS_SRC or pass --src")
    src = Path(src)
    dests = list(args.dests or [])
    env_dests = [
        Path(item) for item in (os.environ.get("CDM_IR_PROGRESS_DESTS") or "").split(":") if item
    ]
    if not dests and env_dests:
        dests = env_dests
    if not dests:
        dests = [src, DEFAULT_DOC_DEST]
    return src, dests


def main(argv: list[str] | None = None) -> None:
    src, dests = _paths_from_env_or_argv(argv)
    doc = apply_updates(json.loads(src.read_text(encoding="utf-8")))
    payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(payload, encoding="utf-8")
        print(f"wrote {dest} nodes={len(doc['nodes'])} edges={len(doc['edges'])}")


if __name__ == "__main__":
    main()
