<div align="center">

# CDM-IR vNext

**证据驱动的施工图智能编译运行时**

把 DWG 施工图编译成可追溯的结构化知识，并据此做方案审查与交付物生成。

[![CI](https://github.com/Xpropel/cdm-ir-vnext/actions/workflows/ci.yml/badge.svg)](https://github.com/Xpropel/cdm-ir-vnext/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Node](https://img.shields.io/badge/node-22%2B-339933.svg)](desktop/package.json)

</div>

![3D 查看器：点选构件查看参数与相关审查问题](docs/assets/viewer-selection.png)

---

## 这是什么

> 本项目源自一次智能建造竞赛的工程实践：在一份真实的 33 张图结构施工图与两份施工方案上，
> 把"AI 能不能看懂并审查施工图"做成一条可复核、可交付的流水线。现在以 MIT 协议开源。

一份施工图里躺着轴网、标高、构件尺寸、平法配筋和上百处文字说明。通用大模型"看图"
可以从图面读出不少东西，但它给不出**这句话出自哪张图的哪个图元**，于是结论无法被复核，
也无法被工程流程接受。

CDM-IR vNext 换了一条路：**先把图纸编译成有身份、有出处、有哈希的结构化知识，
再在知识上做推理。** 整条链路只有一条硬约束：

> 任何结论都必须能回指证据。证据不足时降级为候选 / `unknown` / `not_stated`，
> **不允许补造**。

具体表现为：

- **双解析器对账**：同一份 DWG 同时走开源 LibreDWG 与官方 ObjectARX，两路记录
  并行保留，用 `same_handle` 与语义哈希对账，而不是互相覆盖。
- **分层落盘**：L0–L8 每层都有自己的 manifest 与 `artifact_fingerprint`，跨层引用
  必须链得上；断链即缺陷。
- **LLM 只产出候选**：语义环节的输出必须逐字出现在所引证据里，并经确定性校验，
  才可能成为断言；无凭据时全链仍然可跑，语义层降级为 `not_requested`。
- **闭集裁决**：身份投影之后才生成闭集案件，`use_llm` 才出网，写回默认关闭。

## 架构

```mermaid
flowchart LR
  DWG[".dwg 施工图"] --> L0["L0 制品<br/>DWG 身份 + 双解析器原始输出"]
  L0 --> L1["L1 事实<br/>LibreDWG ∥ ObjectARX"]
  L1 --> L2["L2 文档图谱<br/>目录·图框·Sheet/View·表格·标注"]
  L2 --> L2E["L2 图页证据"]
  PLAN["施工方案<br/>docx / pdf / txt"] --> READ["读图<br/>基准·表格·条款·平法"]
  L2E --> L34["L3/L4 空间观察<br/>轴网·层高·构件候选·梁板通道"]
  READ --> L34
  L34 --> ADJ{"LLM 闭集裁决<br/>use_llm 才出网"}
  ADJ --> L5["L5 断言图<br/>+ adopted / conflicting / unknown"]
  L5 --> L6["L6 建筑对象<br/>柱·桩·承台·梁·板"]
  L6 --> L7["L7 参数化几何<br/>无证据不挤出"]
  L7 --> L8["L8 上下文卡片<br/>对象卡片 + ContextPack"]
  L5 --> OUT["审查结论"]
  L8 --> OUT
```

逐层职责、信任边界与扩展点见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 快速开始

要求 **Python ≥ 3.11**（代码使用 `dataclass(weakref_slot=True)` 与 `re._constants`，二者均为 3.11 引入）。

```bash
python -m pip install -r requirements.txt      # 或 pip install -e .
# 用 uv：uv sync
```

### 最小验证（不需要任何图纸）

```bash
python -m cdm_ir --help
python -m cdm_ir list --runnable
python -m cdm_ir list --json | head -40
python -m unittest discover -s tests
python desktop/dsh/scripts/export-capabilities-dump.py --check   # 退出码 0 = 清单一致
```

跑通这几条就说明环境没问题：编译器主链以标准库为主，`matplotlib` / `Pillow`
是 2D 出图的真实依赖，已列入 `requirements.txt`。

### 全量编译（需要自备输入）

编译器**不内置样例图纸**。四个输入通过环境变量或命令行给出：

```bash
export CDM_IR_DWG_PATH=/path/to/drawing.dwg
export CDM_IR_LIBREDWG_ROOT=/path/to/libredwg-result-root      # manifest.json / objects.jsonl / raw/
export CDM_IR_CAD_IR_ROOT=/path/to/cad-ir-root                 # LibreDWG CAD-IR 包
export CDM_IR_OBJECTARX_ROOT=/path/to/objectarx-result-root    # manifest.json / database_objects.jsonl / ...
export CDM_IR_OUTPUT_ROOT=/path/to/outputs/<project>

python -m cdm_ir run --all
```

只想先确认 L0（比全量轻，只需 DWG + 两个解析结果）：

```bash
python -m cdm_ir run --only L0_artifacts --output-root outputs/<project> \
  --dwg $CDM_IR_DWG_PATH --libredwg-root $CDM_IR_LIBREDWG_ROOT \
  --libredwg-cad-ir-root $CDM_IR_CAD_IR_ROOT --objectarx-root $CDM_IR_OBJECTARX_ROOT
```

产物按层落盘在 `outputs/<project>/<layer>/`：每层一个 `manifest.json`
（含 `artifact_fingerprint` / `outputs` / `content_summary`）+ JSONL 规范化记录；
根目录 `manifest.json` 汇总各层但不复制记录，`store/project.sqlite` 是只读引用索引。
2D 展示：`python -m cdm_ir preview --underlay-only --output-root outputs/<project>`。

## YOLO 权重配置（drawing-gate）

区域提取器用 YOLO 做图框闸门：**主体 / 表格 / 说明 / 图签 / 详图** 五类，
默认 `imgsz=1260`、`conf=0.8`（锁在 `cdm_ir/runtime/drawing_gate/scheme.json`）。

权重与推理环境**不进仓库**，按以下优先级解析：

1. 环境变量 `CDM_IR_YOLO_WEIGHTS` / `CDM_IR_YOLO_PYTHON`
   （可选覆盖 `CDM_IR_YOLO_IMGSZ` / `CDM_IR_YOLO_CONF`）
2. `CDM_IR_YOLO_CONFIG` 指向的 JSON 文件
3. 仓库根 `.drawing-gate.json`（示例见 `.drawing-gate.json.example`）
4. `~/.config/cdm-ir/drawing-gate.json`

```json
{
  "weights": "/path/to/drawings-official-best.pt",
  "python": "/path/to/yolo-venv/bin/python",
  "imgsz": 1260,
  "conf": 0.8
}
```

推理默认走子进程（把 `python` 指到装了 `ultralytics` + `torch` 的解释器）；
当前解释器本身能 `import ultralytics` 时也可在进程内推理。

## 桌面端

Cadh 桌面端是 Electron + React 外壳，把编译器能力做成可对话、可点选、可标注的界面。

```bash
bash tools/vendor_sync.sh                     # 还原 dsh vendor（不入仓）
node desktop/dsh/scripts/start-host.mjs       # 启动 DSH host（默认 127.0.0.1:13080）
cd desktop && pnpm install && pnpm dev:electron
```

![3D 查看器：楼层筛选](docs/assets/viewer-levels.png)

Python 是能力清单的**唯一权威**；`desktop/dsh/fixtures/capabilities.dump.json`
是 HTTP 回退用的快照，**禁止手改**，改动注册表后必须重新生成：

```bash
python desktop/dsh/scripts/export-capabilities-dump.py
python desktop/dsh/scripts/export-capabilities-dump.py --check
```

## 目录

| 路径 | 作用 |
| --- | --- |
| `cdm_ir/` | 编译器主链 L0–L8（artifact → source → document → spatial → assertion → model → geometry → context） |
| `cdm_ir/vnext/` | vNext 应用层、Harness 桥、desktop bridge（capability 门面） |
| `cdm_ir/capabilities/` | 51 个能力门面（Agent 工具层） |
| `cdm_ir/preview/` | 2D_shower / 底图叠层 / 3D 场景渲染 |
| `cdm_ir/disciplines/` | 分专业规则（结构 / 建筑 / 电气 / 暖通…） |
| `cdm_ir/runtime/drawing_gate/` | drawing-gate YOLO 推理客户端（权重与解释器外部注入） |
| `libredwg_parser/` | 独立 LibreDWG 解析器（DWG → 规范化 JSONL） |
| `desktop/` | Cadh 桌面端（Electron + DSH profile + cad-tools 插件） |
| `tools/` | 打包（`package_submission.py`）、回归、查询、回填 |
| `schemas/` | 合同/记录 JSON Schema（vNext 信任边界） |
| `tests/` | 冒烟测试（unittest，无 pytest 依赖） |

## 文档

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 分层数据流、信任边界、扩展点
- [`docs/llm-assisted-tools-architecture.md`](docs/llm-assisted-tools-architecture.md) — 工具内 LLM 辅助的统一架构
- [`docs/review-findings-spec.md`](docs/review-findings-spec.md) — 审查问题记录规范
- [`docs/scene3d-assembly.md`](docs/scene3d-assembly.md) — 3D 场景装配
- [`docs/column-slab-extractors-design.md`](docs/column-slab-extractors-design.md) — 柱/板提取器设计
- [`docs/cross-sheet-completion-design.md`](docs/cross-sheet-completion-design.md) — 跨图页补全设计

## 交付包打包与自检

```bash
python tools/package_submission.py --output /tmp/cdm-ir-vnext-submission.zip
cd /tmp && unzip -q ... && cd cdm-ir-vnext && python -m cdm_ir --help
```

打包器使用显式白名单，并校验 `REQUIRED_PATHS`（含 L0 `cdm_ir/artifacts/`、README
与冒烟测试）；任一主链文件缺失会直接失败。

## 已知限制

- **不含真实图纸**：仓库不附带 DWG、解析结果与 YOLO 权重，`run --all` 需要按上文
  注入本机输入。示例截图来自结构图演示场景，已做脱敏。
- **LLM 语义环节默认用确定性 / 回放 provider**：无凭据时全链仍可跑，语义层降级为
  `not_requested` 或候选状态，不会伪造结论。
- **专业覆盖不均衡**：结构专业最完整（轴网、层高、柱梁板、平法），建筑次之，
  电气/暖通仍以规则与候选为主。
- **单机运行时**：编译是一次性批处理，没有增量重算与多租户隔离。

## 参与贡献

欢迎 issue 与 PR。动手前请读 [`CONTRIBUTING.md`](CONTRIBUTING.md)：
本项目要求改动可追溯、不伪造结论、不提交真实图纸与凭据。
安全问题请按 [`SECURITY.md`](SECURITY.md) 私下报告。

## 许可证

本项目代码以 [MIT](LICENSE) 发布。随仓库分发的 **GNU LibreDWG 为 GPL-3.0-or-later**，
以独立进程方式调用、源码归档只读隔离，详见 [`THIRD_PARTY.md`](THIRD_PARTY.md)。
分发或商业集成前请按该文件逐项复核。

## 引用

```bibtex
@software{cdm_ir_vnext_2026,
  title  = {CDM-IR vNext: an evidence-grounded construction drawing compilation runtime},
  author = {{CDM-IR vNext contributors}},
  year   = {2026},
  url    = {https://github.com/Xpropel/cdm-ir-vnext},
  note   = {MIT License}
}
```

---

<details>
<summary><b>English</b></summary>

**CDM-IR vNext** compiles construction drawings into traceable structured knowledge and
uses it for plan review and deliverables.

Most "LLM reads the drawing" approaches cannot say *which entity on which sheet* a
conclusion came from, so the result cannot be verified. This project compiles the sheet
first: every fact carries a source record, a semantic hash, and sheet coordinates.
Layered L0–L8 artifacts are reconciled across two independent DWG parsers (LibreDWG and
ObjectARX), and a single invariant holds throughout: **every conclusion must trace back
to evidence; otherwise it degrades to a candidate instead of being invented.**

- 325k lines of Python (3.11+), 69 test modules, 51 capability facades, 30+ pipeline stages
- LLM output is candidate-only: values must appear verbatim in the cited evidence
- Runs fully offline with deterministic/replay providers; no credentials required

```bash
python -m pip install -r requirements.txt
python -m cdm_ir --help
python -m unittest discover -s tests
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the layer contract and
[`THIRD_PARTY.md`](THIRD_PARTY.md) for licensing (project code is MIT; bundled GNU
LibreDWG is GPL-3.0-or-later and invoked as a separate process).

</details>
