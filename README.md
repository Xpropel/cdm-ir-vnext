# CDM-IR vNext

证据驱动的施工图智能编译运行时（施工图 → 可追溯的结构化知识 → 方案审查/交付物）。
本仓库是竞赛提交的**源码包**：编译器 `cdm_ir/`、桌面端 `desktop/`、独立 LibreDWG
解析器 `libredwg_parser/`、工具与 JSON Schema 均在此，真实 DWG 与解析结果**不随包分发**。

## 目录

| 路径 | 作用 |
| --- | --- |
| `cdm_ir/` | 编译器主链 L0–L8（artifact → source → document → spatial → assertion → model → geometry → context） |
| `cdm_ir/vnext/` | vNext 应用层、Harness 桥、desktop bridge（capability 门面） |
| `cdm_ir/preview/` | 2D_shower / 底图叠层 / 3D 场景渲染（matplotlib + Pillow） |
| `cdm_ir/runtime/drawing_gate/` | drawing-gate YOLO 推理客户端（权重与解释器外部注入） |
| `libredwg_parser/` | 独立 LibreDWG 解析器（DWG → 规范化 JSONL；上游源码在 `third_party/libredwg/`） |
| `desktop/` | Cadh 桌面端（Electron + DSH profile + cad-tools 插件） |
| `tools/` | 打包（`package_submission.py`）、回归、查询、回填等工具 |
| `schemas/` | 合同/记录 JSON Schema（vNext 信任边界） |
| `tests/` | 冒烟测试（unittest，无 pytest 依赖） |

## 环境要求

- **Python ≥ 3.10**（代码使用了 `dataclass(slots=True)` 与 PEP 604 语法；系统
  `/usr/bin/python3` 是 3.9，会 ImportError；本机可用 `/opt/anaconda3/bin/python3`）。
- 依赖：

  ```bash
  python -m pip install -r requirements.txt     # 或 pip install -e .
  # 使用 uv：uv sync
  ```

  `cdm_ir/` 识别主链以标准库为主；`matplotlib` / `Pillow` 是 `cdm_ir/preview/`
  （2D_shower 出图与叠层）的真实运行依赖，已列入 `requirements.txt` /
  `pyproject.toml` / `uv.lock`。
- **drawing-gate 的 YOLO 推理不在默认依赖里**：需要独立的 ultralytics+torch
  环境，权重与解释器按下文“YOLO 权重配置”注入本机路径。

## 最小验证（不需要 DWG）

```bash
python -m cdm_ir --help
python -m cdm_ir list --runnable
python -m cdm_ir list --json | head -40
python -m unittest discover -s tests -v
python desktop/dsh/scripts/export-capabilities-dump.py --check   # 退出码 0 = 桌面回退清单与权威注册表一致
```

## 全量编译（需要真实输入）

编译器不内置样例图纸路径，四个输入通过环境变量或命令行给出：

```bash
export CDM_IR_DWG_PATH=/path/to/drawing.dwg
export CDM_IR_LIBREDWG_ROOT=/path/to/libredwg-result-root      # 含 manifest.json / objects.jsonl / raw/
export CDM_IR_CAD_IR_ROOT=/path/to/cad-ir-root                 # LibreDWG CAD-IR 包
export CDM_IR_OBJECTARX_ROOT=/path/to/objectarx-result-root    # 含 manifest.json / database_objects.jsonl / ...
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

- 类别固定 5 类：**主体 / 表格 / 说明 / 图签 / 详图**；默认 `imgsz=1260`、`conf=0.8`
  （锁在 `cdm_ir/runtime/drawing_gate/scheme.json`）。
- 权重文件与 YOLO 解释器**不进仓库**，按以下优先级解析：

  1. 环境变量：`CDM_IR_YOLO_WEIGHTS`、`CDM_IR_YOLO_PYTHON`（可选覆盖
     `CDM_IR_YOLO_IMGSZ` / `CDM_IR_YOLO_CONF`）；
  2. `CDM_IR_YOLO_CONFIG` 指向的 JSON 文件；
  3. 仓库根 `.drawing-gate.json`（示例见 `.drawing-gate.json.example`）；
  4. `~/.config/cdm-ir/drawing-gate.json`。

  ```json
  {
    "weights": "/path/to/drawings-official-best.pt",
    "python": "/path/to/yolo-venv/bin/python",
    "imgsz": 1260,
    "conf": 0.8
  }
  ```

  推理默认走子进程（把 `python` 指到装了 ultralytics+torch 的解释器）；
  当前解释器本身能 `import ultralytics` 时也可在进程内推理。

## 桌面端

```bash
node desktop/dsh/scripts/start-host.mjs     # 启动 DSH host（默认 127.0.0.1:13080）
cd desktop && pnpm install && pnpm dev:electron
```

`desktop/dsh/fixtures/capabilities.dump.json` 是 cad-tools HTTP 回退的 capability
清单，**禁止手改**；改动 Python 权威注册表后重新生成：

```bash
python desktop/dsh/scripts/export-capabilities-dump.py
python desktop/dsh/scripts/export-capabilities-dump.py --check
```

## 交付包打包与自检

```bash
python tools/package_submission.py --output /tmp/cdm-ir-vnext-submission.zip
cd /tmp && unzip -q ... && cd cdm-ir-vnext && python -m cdm_ir --help
```

打包器使用显式白名单，并会校验 `REQUIRED_PATHS`（含 L0 `cdm_ir/artifacts/` 与本
README、冒烟测试）；任一主链文件缺失会直接失败，避免再出现“源码目录被当产物目录
剪掉”的静默丢文件。

## 已知限制

- 提交包不含真实 DWG、解析结果与 YOLO 权重，`run --all` 需要按上文注入本机输入。
- LLM 语义环节默认使用确定性/回放 provider；无凭据时全链仍可跑，语义层降级为
  `not_requested` / 候选状态，不会伪造结论。
