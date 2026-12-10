# 架构

CDM-IR vNext 把施工图编译成**可追溯的结构化知识**：输入是一份 DWG 与配套的施工方案
文档，输出是一层层落盘的规范化记录、断言图、建筑对象、参数化几何，以及能回指到
具体图页与文字的证据链。

设计上只有一条硬不变量：

> **任何结论都必须能回指证据。** 证据不足时降级为候选 / `unknown` / `not_stated`，
> 不允许补造。

---

## 1. 分层数据流

```
DWG ──┬─ LibreDWG  ─┐
      └─ ObjectARX  ─┴─ L1 事实 ── L2 文档图谱 ── 图页证据 ──┐
                                                          ├─ L3/L4 空间观察
施工方案 docx/pdf ── 读图（基准/表格/条款/平法）───────────┘        │
                                                                  ▼
                                              LLM 闭集裁决（可选、默认关）
                                                                  │
                                                     L5 断言图 ── L5 属性裁决
                                                                  │
                                        L6 建筑对象 ── L7 参数化几何 ── L8 上下文卡片
                                                                  │
                                                    项目索引 / SQLite 引用库 / 2D·3D 预览
```

| 层 | 做什么 | 不做什么 |
| --- | --- | --- |
| **语义契约** `semantic_contract` | 写出 9 层对象类型与状态域的机器可读契约 | — |
| **L0** `artifacts` | 登记 DWG 身份与两个解析器的原始输出 | 不解析语义 |
| **L1** `source` | LibreDWG 与 ObjectARX 的类型化记录；统一身份、语义哈希、`same_handle` 对账 | 两个解析器**并行保留**，不互相覆盖 |
| **L2** `documents` / `evidence` | 目录、图框、Sheet/View、表格与标注；按 Sheet 收源记录与关键文字 | 不猜图名 |
| **读图** `reading_knowledge` | LLM 读基准、表格、说明条款、平法；平法消费标注行栈 | 不直接改图面结论 |
| **L3/L4** `spatial` | 轴网装配、层高、构件候选、梁板通道 | 轴线/文字/尺寸由提取器提供，本级不重算 |
| **裁决** `llm_adjudication` | 闭集案件生成与裁决；`use_llm` 才出网，写回默认关 | 不做自由文本生成 |
| **L5** `assertions` | 从观察写断言并回写条款作用域；属性裁决为 `adopted` / `conflicting` / `unknown` | 不隐式采纳 |
| **L6** `model` | 柱/桩/承台/梁/板实例化 | **不补造缺失参数** |
| **L7** `geometry` | 竖向链求解与实体 | **无证据不挤出** |
| **L8** `context` | 带证据链的对象卡片与 ContextPack | — |

### 提取器族

图签、轴网、表格、区域、标注、尺寸、线桶、块普查、管道网络等提取器是**旁路**：
它们从 `spatial_observations` 复盘出候选，默认不在主链里，失败只写 `partial coverage`，
不阻断 L5–L8。

---

## 2. 目录结构

```
cdm_ir/
  pipeline/        单元注册表、运行上下文、manifest 汇总
  artifacts/  source/  documents/      L0–L2
  reading/  extractors/  spatial/     读图与提取器
  adjudication/  assertions/          裁决与断言
  model/  geometry/  context/         L6–L8
  disciplines/     分专业规则（结构 / 建筑 / 电气 / 暖通…）
  capabilities/    51 个能力门面（工具层）
  vnext/           vNext 应用层、desktop bridge、provider
  preview/         2D_shower / 底图叠层 / 3D 场景
  runtime/         drawing-gate（YOLO 子进程客户端）
  storage/  indexes/  ledger/         引用库与账本
  kernel/  contracts/  governance/    内核、契约、治理
libredwg_parser/   独立的 LibreDWG 解析器（DWG → 规范化 JSONL）
desktop/           Cadh 桌面端（Electron + DSH profile + cad-tools 插件）
tools/             打包、回归、查询、回填
schemas/           合同/记录 JSON Schema（vNext 信任边界）
tests/             冒烟测试（unittest）
```

---

## 3. 产物与可追溯性

每层产物写到 `outputs/<project>/<layer>/`：

- 每层一个 `manifest.json`：`artifact_fingerprint`、`outputs`、`content_summary`
- 同级 JSONL 规范化记录
- 根目录 `manifest.json` 汇总各层，但**不复制记录**
- `store/project.sqlite` 是只读引用索引，权威仍在各层目录

`artifact_fingerprint` 是跨层引用的锚点：L5 断言引用 L3/L4 观察，观察引用 L2 图页证据，
证据引用 L1 源记录。断链即视为缺陷。

---

## 4. 信任边界

```
desktop (TypeScript)  ──HTTP──▶  cdm_ir/vnext/server.py  ──▶  capabilities（Python 权威）
        ▲                                    │
        └──── capabilities.dump.json ◀───────┘  由 export-capabilities-dump.py 生成
```

- **Python 是能力清单的唯一权威**。`desktop/dsh/fixtures/capabilities.dump.json`
  是 HTTP 回退用的快照，**禁止手改**；改动注册表后必须重新生成，CI 里 `--check` 把关。
- JSON Schema（`schemas/`）是 vNext 的合同层，跨进程传递的结构都要过校验。
- LLM 只产出**候选**，必须通过确定性校验（值必须逐字出现在所引证据中）才能成为结论。

---

## 5. 桌面端

```
Electron renderer (React 19 + Vite)
        │  IPC / bridge.ts
        ▼
Electron main  ──▶  DSH host（third_party/deepseek-harness，vendor 还原，不入仓）
        │                  │  由 desktop/dsh/profile 的 cordis.patch.yml 定制
        │                  ▼
        └────────▶  cdm_ir/vnext/server.py（cad-tools HTTP 回退）
```

- `third_party/deepseek-harness/` 只读，定制一律放在 `desktop/dsh/`。
- 会话、provider 与凭据由 `cdm_ir/vnext/provider_*.py` 管理；密钥只从环境变量或
  本机配置读取。
- 2D 画布、3D 查看器、方案抽屉与审查结果弹层都在 renderer，数据经 bridge 走能力层。

---

## 6. 扩展点

| 想加什么 | 改哪里 |
| --- | --- |
| 新的编译阶段 | `cdm_ir/pipeline/units.py` 注册 `PipelineUnit` + `stages.py` 写 `STAGE_BUILDERS` |
| 新的图形提取器 | `cdm_ir/extractors/manifests.py` + `registry.py` |
| 新的专业规则 | `cdm_ir/disciplines/<discipline>/rules/` |
| 新的 Agent 工具 | `cdm_ir/capabilities/`，随后重新生成 capability dump |
| 新的桌面视图 | `desktop/renderer/src/display/` |
| 新的存储形态 | `schemas/` 先定合同，再动 `storage/` |

---

## 7. 质量保障

- `python -m unittest discover -s tests`：69 个测试文件，覆盖各层与桥接
- `export-capabilities-dump.py --check`：桌面回退清单与权威注册表一致
- `desktop` 的 `pnpm typecheck`：渲染端类型检查
- CI 在 Python 3.10 / 3.12 / 3.13 上跑同一套冒烟

已知边界：提交包不含真实 DWG、解析结果与 YOLO 权重；LLM 语义环节默认使用确定性
/ 回放 provider，无凭据时全链仍可跑，语义层降级为 `not_requested` 或候选状态。
