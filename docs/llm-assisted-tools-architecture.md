# 工具内 LLM 辅助：统一架构与升级方案

状态：设计稿（仅规划，未改任何代码）。基线 `HEAD 50a1e98`，数据为一份结构图（1 个 DWG → 33 张图）与两份施工方案；真实图纸与方案文本不随仓库分发。
配套文档：`docs/column-slab-extractors-design.md`（柱/板提取器，另一位规划者负责）。本文定稿前已读过它的 v1 稿，对它第 5.4 节提出的八条接口需求逐条作答，见 6.4。两份文档不一致的地方以 6.4 为准。

**实施决定（2026-11-10，按 8.1 各项的建议暂定，负责人可以改）：**

- 8.1 第 1 项：允许把方案图片发给 DeepSeek 做转写，限定为工具内部、有审计的调用。
- 第 2 项：开发期辅助默认关闭，验收通过后按项目打开；预热放 Phase 2。
- 第 3 项：依据含图片转写的问题不强制降级，由服务端盖章，界面标“图片转写·待核对”并排显示原图。
- 第 4 项：暂不配第二个读图模型，自检失败即降级为不转写。
- 第 5 项：D1、D2 先在 `/tmp` 副本验证，官方产物的重编译另行安排。
- 第 6 项：图纸内部取值不一致时不让模型裁决，归 `needs_confirmation` 并列出各处 handle。
- 第 7 项：柱/板工具的辅助采用分两步（6.4）；柱/板文档已加注。
- 实施顺序：第一批为 Phase 0、柱/板第一期（WP-A 到 WP-H）和方案图片转写（WP1-1、WP1-5、WP1-6）；第二批为候选消歧（WP1-2）和确定性修复（WP1-3）；第三批为柱/板进建筑模型与三维，以及 Phase 2。
- **2026-11-10 补充（跨图补全、全项目骨架、模型设定）**：`docs/cross-sheet-completion-design.md` 已被采纳为基础（其中第 10.1 节的决定同为暂定）。它改了本文下列条目，正文各处已加"2026-11-10 更新"的注；不一致时以这里和该文档为准。
  - **模型设定（业主 2026-11-10 定）**：目标配置是 DeepSeek V4.1 Flash（代码里的 `deepseek-flash`）、思考 MAX、输出上限 128K、上下文 1M。智能体会话和工具内部调用都用这一套（业主 2026-11-11 确认）：辅助任务一律声明 `max`，每次请求显式传入，全部在后台任务里跑（3.15 的 2026-11-11 更新）。涉及 0 第 4 条、3.11、3.15、3.18。
  - **模型调用放后台，两步规则不变**：思考 MAX 单次调用实测中位 115 秒、最长 314 秒，放不进任何工具的超时。模型调用移到后台任务；`assist.resolve` 改为"读取已存结果，或提交后台任务并返回 `running`"；预热（WP2-2）提前，成为辅助开启时的默认行为。涉及 3.1、3.9、3.11、6.3 的 WP0-3 和 WP2-2、6.4、8.1 第 2 项。
  - **3.1**：写 Ground 的提取器可以读取全项目的解析数据做跨图补全，这属于确定性计算。
  - **3.8、3.9**：提案表和信封字段的增补（跨图通读、模型提出的缺口；来源闭集加 `cross_sheet`；读取类工具返回 `gaps[]`）。
  - **WP1-3**：D1、D2 的几何部分先做成共用的纯函数（该文档的 X1，已开工），编译期和全项目证据索引共用。

本文的数字分三类，正文中逐处标明：

- **实测**：本次只读测量或探针得到。
- **代码事实**：读代码确认。
- **假设**：未验证，已列入对应工作包的首个验收项。

---

## 0. 结论先行

1. **现有 LLM 层从未在官方图纸上跑过，也接不上 DeepSeek。** `cdm_ir/llm` 只有两个命令行后端（Cursor、Codex），官方编译产物里全部语义任务都是 `not_requested`，`llm_call_total: 0`。所以第一步不是升级工具，而是补一个公共底座（Phase 0）。
2. **只做三项带 LLM 的升级，外加两项不带 LLM 的确定性修复。** 现有 84 个能力里，7 个只加只读叠加或小扩展，2 个桩启用，其余 75 个本文不动（其中 `extract.column_schedule_table` 由柱/板文档做确定性调整）；新增 2 个工具。
   - 做：方案图片转写；图纸候选消歧/补值；柱/板提取器的两个辅助点（标高名称归并、板说明例外条款，内容见另一份文档，接口由本文规定）。
   - 先做确定性修复：同行/续行文字拼接；说明页表格的行列归属。
   - 门控实验：编译期休眠任务用新后端试跑一次，按数据决定去留。
3. **LLM 不进入任何写 Ground 的能力。** 辅助结果只进 Workspace 层的独立流（`origin=llm`、`status=proposed`），确定性工具只读取并叠加展示。这条用测试强制。
4. **探针结果支持上述方案。** `deepseek-flash` 能读图（两张方案表格图转写全对，照片不编造文字）；关闭思考后单次 0.7–3.9 秒；`json_object` 模式 7 次全部直接可解析。`deepseek-v4-pro` 会静默丢图；`json_schema` 不可用；开着思考会把输出额度耗尽。
   - **2026-11-10 更新**："开着思考会把输出额度耗尽"是 4,096 输出上限下的结论。按业主的设定把上限放到 131,072 后，思考 MAX 实测 34 次，单次最多用到 54,760 token，没有出现截断；代价是单次 14–314 秒（中位 115 秒）。见 `docs/cross-sheet-completion-design.md` 6.4–6.7。
5. **逐字校验挡不住"关联错"。** 表格归属探针里 8 行全部通过逐字校验，却有 3 行归错了类别。因此行列归属、主体关联必须由几何代码算，LLM 只做闭集选择和可逐字核对的取值。

---

## 1. 现状盘点

### 1.1 现有 LLM 层怎么工作（代码事实）

| 部件 | 位置 | 行为 |
|---|---|---|
| Provider | `cdm_ir/llm/provider.py` `LLMProvider` | `complete(prompt, output_schema, sample_index)`、`complete_json`、`complete_many(requests, max_workers)`。后端只有 `cursor`（`agent -p --mode ask`）和 `codex`（`codex exec`）。返回文本只做 `json.loads`，**不按 schema 校验**。只收文本，不收图片。 |
| 设置 | `cdm_ir/llm/settings.py` | `CDM_IR_LLM_BACKEND`（默认 `cursor`，`normalize_backend` 只认 cursor/codex）、`CDM_IR_LLM_MODEL`、`CDM_IR_LLM_MAX_CONCURRENCY`（默认 10）、`CDM_IR_LLM_TIMEOUT_S`（默认 180 秒）。 |
| 门控 | `cdm_ir/llm/runtime.py` | `run_gated_cli` + 进程级信号量；`CDM_IR_REAL_LLM_DISABLED` 硬关；发 `llm_call_started/finished` 事件。 |
| 缓存 | `cdm_ir/llm/cache.py` `LLMCache` | sqlite，键为 `request_key(prompt, schema, model, reasoning_effort)` 的 sha256 再加 `sample_index`；另写 `cache-events.jsonl`。 |
| 任务执行 | `cdm_ir/llm/task_runner.py` `LLMTaskRunner` | `TaskBatch`、`make_batches`、`run`、`call_record`、`standard_llm_meta`（状态 `completed / not_requested / provider_unavailable`）。 |
| 防伪校验 | 同上 + `cdm_ir/core/antiforgery.py` | `number_verbatim_supported`、`text_verbatim_supported`、`enum_supported`、`closed_evidence_refs`、`normalise_text`、`compact_text`。 |
| 提案信封 | `schemas/llm-semantic-proposal-output.schema.json` | `proposals[field, value_json, evidence_refs, state, reason]`。 |
| 闭集裁决 | `cdm_ir/adjudication/runner.py` | 每个 case 带 `options`、`allowed_evidence_refs`、`allowed_value_texts`、`case_fingerprint`；`_validate_model_row` 校验选项闭集、证据子集、取值逐字；`FORBIDDEN_KEYS` 拦坐标类键。裁决落 `outputs/<p>/adjudication/verdicts/*.jsonl`，回写开关 `APPLY_ENABLED = False`。 |
| 调用点 | `cdm_ir/reading/*`、`cdm_ir/observations/*`、`cdm_ir/documents/*`、`cdm_ir/extractors/common/level_elevation.py`、`cdm_ir/adjudication/runner.py` | 全部在**编译流水线**里，受 `use_llm` 控制。 |

一个容易踩的细节：`complete` 在 `sample_index=None` 时会按请求键自增采样号，同一进程第二次发同样的请求会得到新的采样号而不命中缓存。辅助调用必须显式传 `sample_index=0`。

**WP0-1 落地后的变化（2026-11-10）。** 上表是规划时的快照，下面几条以代码为准：

- 后端多了 `deepseek`（`cdm_ir/llm/backends/openai_http.py`，OpenAI 兼容 HTTP）。`LLMProvider.deepseek(...)` 或 `backend="deepseek"`；`complete(..., images=(), timeout_s=None)` 可带图片；有 `output_schema` 时返回值按 schema 校验。
- `timeout_s` 是整次调用的墙钟上限，域名解析、连接、握手、发送、接收、一次重试、图片预处理都算在内。默认 `CDM_IR_LLM_HTTP_TIMEOUT_S`（20 秒）。
- 失败统一为 `HttpBackendError`，带 `.kind`（`timeout`、`network`、`rate_limited`、`server_error`、`invalid_json`、`schema_mismatch`、`unsupported_image` 等）。
- 设 `CDM_IR_LLM_BACKEND=deepseek` 会把**所有**走默认后端的调用点（包括编译流水线）都切到 DeepSeek，不只是辅助调用。`CDM_IR_LLM_MODEL` 只在它和 `CDM_IR_LLM_BACKEND` 指向同一个后端时才对 HTTP 后端生效。
- DeepSeek 后端固定温度 0，同一请求的多次采样结果相同。靠多采样投票的任务在这个后端上等于单次采样。

### 1.2 官方数据上的实际状态（实测，只读）

- `outputs/official-structure/knowledge/reading_trace.json`：`llm_semantic_proposals_enabled: false`，`llm_call_total: 0`。
- 标高基准 17 个候选、0 个解出；表格 3 个已分类、4 个未分类；说明规则 0 条；适用范围规则 0 条；平法标注 4766 个候选未请求；裁决 0 个 case。
- `documents/note_items.jsonl` 是空文件。也就是说，即使打开开关，编译期的"说明条款结构化"任务也没有输入。
- 33 张图的图名、图号、视图类型全部由确定性代码解出（33/33）。

### 1.3 能力层与治理（代码事实）

- 能力清单 84 行：56 个已启用，28 个是桩；宪法白名单 78 个；智能体实际可见 55 个。
- `CapabilitySpec` 有 `deterministic: bool`，类别是闭集（`ground_query / deterministic_extract / deterministic_compute / workspace / governance / view`）。
- `ToolRuntime` 用线程 future 按 `spec.timeout_seconds` 超时。**超时后工作线程不会被杀**，会继续跑完。
- Ground 写入：`CapabilityGroundWriter` 要求 `spec.deterministic`，盖章 `origin=deterministic`；`GroundFact` 构造时拒绝 LLM 类的 producer 名（`is_forbidden_llm_producer`）。
- Workspace：`cdm_ir/workspace/models.py` 的 `Claim / PropertyHypothesis / RelationDraft / UnresolvedSlot / ObjectDraft` 接受 `origin=llm`，但要求 `evidence_refs` 非空、状态固定为 `proposed`。`cdm_ir/commit/policy.py` 规定 LLM 草案永不自动接受。`cdm_ir/views/service.py` 已把 LLM 来源的属性标成 `llm_inference`。
- 审查问题库 `review/findings.jsonl` 是"模型结论"的先例：非 Ground、`origin "llm"`、追加写。
- 宪法 `forbidden_inferences` 含 "image input or output"；L0 铁律 `no_media` 写的是"不接收、不产出图像"。两者约束的都是**智能体回合**。
- DSH 侧：工具超时 = `timeout_seconds × 1000`；`maxParallelToolCalls: 4`；会话 600 秒；persona 上限 4096 字节，现为 3976（2026-11-11 INT-1：图片句改为只引 plan_read_images 的转写，方案问句里 assist_resolve 限于提取器提示要求时调用）。

### 1.4 能复用什么，缺什么

**可直接复用：**

- `LLMProvider` 的缓存、并发门控、事件、`complete_many`。
- `LLMTaskRunner` 的批处理、调用记录、状态元数据。
- 四个防伪校验函数和 `FORBIDDEN_KEYS`。
- 裁决层的 case 形状（选项闭集 + 证据闭集 + 指纹）。
- 密钥：`cdm_ir/vnext/credentials.py` 的 `resolve_api_key`、`redact`。
- 存储：Workspace 记录模型与 `WorkspaceStore`。
- 项目目录里已有且为空的 `cache/llm/`。

**缺的（Phase 0 要补）：**

1. HTTP 后端。现有后端只有命令行，单次默认 180 秒，放不进 30–60 秒的工具超时。
2. 图片输入。
3. 客户端 schema 校验（DeepSeek 不支持 `json_schema`，见 7）。
4. 面向工具的预算控制：按截止时间停、按会话限量。
5. 审计日志和回放 provider。
6. 能力侧的接入点：执行器拿不到项目目录、Workspace 流和会话号以外的辅助服务。

`cdm_ir/vnext/http_provider.py` 里有一套给旧智能体回合用的 HTTP provider，但它按设计拒绝媒体（`reject_media`），且围绕工具调用和流式回合构建。**不复用这个类**，只复用它的地址常量 `DEEPSEEK_BASE_URL` 和密钥解析。

---

## 2. 工具盘点与取舍

### 2.1 准入规则

一项能力要加 LLM 辅助，必须同时满足：

1. 有具名的失败模式，并在官方数据上数得出来。
2. 确定性修法已经试过或已说明为什么不够。
3. 子判定是闭集的、可由代码核对的；唯一例外是图片转写，它走单独的标注规则。
4. 指标、标注样本和阈值在写代码前定好。
5. 延迟放得进工具超时的一半。

不满足任何一条就不做。智能体本身已经在上下文里做的事（排序、判断、写结论），不在工具里再做一遍。

### 2.2 实测到的失败模式

| 编号 | 失败模式 | 证据（实测） |
|---|---|---|
| F1 | 方案里的表格是图片，文本读取看不到 | 《混凝土工程施工方案》1.3 节"混凝土结构各部位砼强度等级详见下表："后面是 `image4.png`（870×725）。`plan.read` 只报 `embedded_images: not_transcribed`。《钢筋工程施工方案》正文有 26 张图，其中 `image8.png` 是搭接/连接要求表。 |
| F2 | 图纸候选大多不能直接用于判定 | Ground 里 718 条 `structure_extraction_candidate`，`decision_eligible` 只有 144 条，574 条不合格（未解出 572，置信度低 204）。 |
| F3 | 关键词误命中 | 例：`24420` "填充墙净高>4m,在墙高中间设置水平系梁LL-1(…)" 被归为"钢筋搭接长度"；"20厚1:2水泥砂浆找平保护层" 被归为"混凝土保护层厚度"；"专用钢板网隔断" 被归为"钢材牌号"。 |
| F4 | 取值在相邻文字里 | `84194` 的 `82B88` "2.本工程防水的设计抗渗等级为" 未解出，值 `P8` 是同一行右侧的独立文字 `82D00`。另有续行情况：值在下一行。 |
| F5 | 说明页表格被跳过 | `84944`、`84194`、`83DEC` 三张说明页 `table_extractor` 状态为 `skipped_title`。`84944` 的强度等级表因此成了散字，"柱、剪力墙C40," 没有行范围，`P8` 的注也丢了。 |
| F6 | 适用主体不明确 | `concrete_durability` 44 条 `member_not_explicit_in_source`；`scope_binding` 74 条 `no_explicit_structural_scope`。 |
| F7 | 柱、板没有产出 | 编译产物 `components/column_extractor`、`slab_extractor` 的 `record_count` 都是 0；`candidate_groups.jsonl` 里只有 330 条梁。7 张柱平面、8 张板平面已被识别出来。 |
| F8 | 基础编号不明确 | `foundation` 269 条全部 `foundation_mark_not_explicit_in_source`。 |

`extract.column_extractor` 和 `extract.slab_extractor` 的真实状态：**能力层是桩**（`_EXTRACT_STUBS`，`enabled=False`）；**编译层有真代码**（`cdm_ir/disciplines/structure/extractors/column.py` 233 行、`slab.py` 1068 行，由 `cdm_ir/observations/candidates.py` 调用），但在官方图上产出为 0。

柱/板文档查明了原因，都是确定性问题：图面 1 单位 = 100 mm，尺寸阈值却按毫米比较；柱号正则不认 `KZ-1`；板提取器规定"没有编号就不是板"，而本项目楼层板全部无号。**F7 不是 LLM 能解决的问题**，要靠重写读图规则。

### 2.3 要做的升级

#### U1 方案图片转写（新工具 + 扩展 `plan.read`）

- **子步骤**：把方案正文里的图片转成文字和表格行。
- **失败模式**：F1。
- **预期收益**：两份方案共 32 张正文图片进入可读、可搜范围。直接解锁"方案强度等级表缺柱/剪力墙 C40"这类问题：图纸 `84944` 的强度表有"柱、剪力墙C40,"一格，方案图片里对应的那一行是"柱、剪力墙梁板C35"，没有 C40（探针 8）。
- **风险**：转写是开放输出，无法逐字核对；图片会发到 DeepSeek；只有一个模型能读图。
- **回退**：转写不可用时 `plan.read` 只多出图片位置块（确定性信息），仍报 `not_transcribed`，其余输出不变。
- **形态**：新工具 `plan.read_images` 负责调用模型；`plan.read`、`plan.search` 只读取已存的转写并标注来源。

#### U2 图纸候选消歧/补值（新工具 `assist.resolve` + 只读叠加）

- **子步骤**（都是闭集）：
  - a. 条款是否真的在说这个属性（处理 F3）。
  - b. 取值在哪：条款内 / 相邻文字 / 仅引用规范图集 / 无（处理 F4）。
  - c. 适用主体，从证据里出现过的构件词中选（处理 F6）。**未探针**，首周用标注样本验证，不达标就砍掉这一项。
- **范围**：首期只覆盖 `structure_general_rules`（148 条未解出）、`concrete_durability`（44）、`scope_binding`（74），共 266 条。
- **预期收益**：探针里 24 条真实未解出候选，10 条被判为"与该属性无关"，8 条"仅引用规范"，2 条"无法判断"，4 条给出取值（2 条正确：`P8`、`25mm`；2 条有问题，见风险）。主要收益是**降噪**：四分之三的"未解出"其实不是缺值。
- **风险**：语义错判。探针里 1 条把拆模强度 `3MPa` 当成了强度等级，取值模式校验可以剔除；1 条把 `La>=1000` 取成 `1000`，丢了比较算子，算子要由代码解析。
- **回退**：不可用时候选照旧返回，不带叠加块。
- **不在范围内**：`foundation` 269 条（F8 是几何关联问题，文字里没有答案）；`detail_opening` 111 条（未测量）；`reinforcement` 的 30 条 `notation_unparsed`（该写确定性文法）。

#### U3 柱/板提取器（启用两个桩，带两个辅助点）

内容由 `docs/column-slab-extractors-design.md` 决定。它的主体是确定性读图库，只在两处设了辅助：

- **A1 标高名称归并**（`structure.level_alias`）。失败模式：柱表 210 行里 56 行的端点是名称（"基础顶面"35 行、"楼梯屋面"21 行），同一层有 4 种写法。全项目 1 次调用。
- **A2 板说明例外条款拆解**（`structure.slab_note_clause`）。失败模式：7 条带范围的例外条款句式各不相同。每张有未解析条款的图 1 次调用，本项目 5 张。

它明确不设辅助的地方与本文立场一致：柱号与轮廓绑定（规则 198/198）、柱表解析（210/211）、板区格判别、配筋文字归属，都是几何问题。

本文只规定接口（6.4）：提取器是确定性的 Ground 写入者，自己不调模型；A1、A2 作为任务注册到共享层，由 `assist.resolve` 执行；提取器读取已存的提案并叠加。

### 2.4 先做的确定性修复（不带 LLM）

| 编号 | 修复 | 位置 | 理由 |
|---|---|---|---|
| D1 | 同行右侧、续行文字拼接后再取值 | `cdm_ir/disciplines/structure/extractors/general_rules.py` | F4 的 `P8` 用几何就能解（同行，dx 57.4，dy 0.6）。能用代码解的不交给模型。 |
| D2 | 说明页表格不再整页跳过，先出行带/列带 | `cdm_ir/spatial/table_extractor.py`，下游 `concrete_durability.py` | F5。探针证明模型做行归属不可靠（3/8 错），必须由几何算。表头"结构类别/强度等级/抗渗等级"用关键词即可；"柱、剪力墙C40," 用正则拆。 |

D2 做完后，如果还有表头认不出，把它作为 U2 的一个闭集任务（表头角色选择），不另起一项升级。

### 2.5 门控实验

**E1 编译期休眠任务试跑。** Phase 0 的 HTTP 后端让它几乎零成本：设 `CDM_IR_LLM_BACKEND=deepseek`，在 `/tmp` 的副本上编译一次，对比指标。只看有真实输入的任务：标高基准（17 个候选）、表格分类（4 个未分类）、标高体系（18 个标高全部 `unresolved_no_llm_proposal`）。平法标注 4766 个候选量太大，默认排除。说明条款任务没有输入（`note_items` 为空），不测。达不到 5.2 的门槛就保持关闭。

试跑时注意两点：DeepSeek 后端温度固定为 0，多次采样得到同一个答案，采样一致率这类指标没有意义，只看单次结果对不对；编译期任务用 `complete_many` 成批发请求，批量大于并发数时要显式传足够的 `timeout_s`，否则排在后面的请求会因为排队时间耗尽预算而超时。

标高这一块与 A1 是同一件事。**标高名称归并只保留 A1 一套实现**，提案只存一份。Phase 1 只有柱/板工具读它；`extract.storey_elevation_system` 和编译期要不要也读，等 A1 过了门槛再定，要读也是读这一份。E1 对标高体系的试跑只作对照，不产生第二套提示词。

### 2.6 全部能力的处置

**ground（3）**

| 能力 | 处置 | 理由 |
|---|---|---|
| `ground.search_text` `ground.query` `ground.expand` | 保持确定性 | 检索原语，调用最频繁；语义选择由智能体做。加模型会让检索不可复现并拖慢每一步。 |

**plan（8）**

| 能力 | 处置 | 理由 |
|---|---|---|
| `plan.read` | 确定性核心不变，**加只读叠加** | 在图片所在段落位置输出图片块；有已存转写就带上并标注来源。自身不调模型。 |
| `plan.search` | 保持确定性，搜索范围加上已存转写 | 转写文字参与检索，命中项标注 `llm_transcription`。 |
| `plan.list` `plan.sections` | 不升级 | 纯目录和章节树，无失败模式。 |
| `plan.locate` | 不升级，只加叠加标记 | 词面排序、带 handle 的优先，已可用；没有测到排序失败。语义挑选是智能体的事。 |
| `plan.cross_check` | 不升级 | 确定性配对，只用合格候选。 |
| `plan.annotate_review` | 不升级，小扩展 | 图片锚定的问题把批注挂到图片所在段落。 |
| `plan.intake`（内部） | 不升级 | 它写 Ground。图片内容不得进 Ground（见 4.1）。 |
| **`plan.read_images`** | **新增** | U1。 |

**review（4）**

| 能力 | 处置 | 理由 |
|---|---|---|
| `review.drawing_evidence_for_plan` | 保持确定性，加只读叠加 | 候选卡片附带已存的辅助提案。 |
| `review.full_plan_against_drawings` | 不升级 | 确定性全量对照。 |
| `review.findings.record` | 不加模型，扩展校验 | 支持图片锚点；由服务端盖 `assist_basis` 章（4.2）。 |
| `review.findings.list` | 不升级，透传 `assist_basis` | — |

**extract（35：11 个已启用，24 个桩）**

| 能力 | 处置 | 理由 |
|---|---|---|
| `extract.sheet_census` `extract.region_extractor` `extract.title_block_extractor` | 不升级 | 33/33 图名、图号、视图类型已解出。 |
| `extract.axis_grid` | 不升级 | 轴网是几何。 |
| `extract.annotation_object_end` `extract.pingfa_beam_mark` `extract.section_index_reconcile` | 不升级 | 几何绑定与文法；梁已产出 330 条。 |
| `extract.storey_elevation_system` | 不升级，看 E1 和 A1 | 标高问题在编译期，先做实验。名称标高的提案只有 A1 一份（2.5）。 |
| `extract.column_schedule_table` | 不加模型；确定性调整 | 本项目柱表是截面大样式，现有行列式解析读不出。柱/板文档 6.4 用规则解决（210/211），不需要模型。 |
| `extract.door_window_schedule_extractor` | 不升级 | 建筑专业，官方图无数据。 |
| `extract.structure_specialist_ground` | 保持确定性 | 它是 Ground 发布者。U2 放在它旁边，不放进它里面。 |
| `extract.column_extractor` | **启用**，确定性，只读叠加；**不接识图** | U3。自己不调模型，只读已存的 A1 提案。柱和柱表规则已读对（10/33 柱 66 根），不需要模型识图。按 mark 查时同一编号在没传的图上的，点名这些图并给出再查参数。墙柱属于剪力墙，指向剪力墙工具。 |
| `extract.slab_extractor` | **启用**，确定性，只读叠加 | U3。自己不调模型，只读已存的 A2 提案。 |
| `extract.structure_wall_band_extractor` | **启用**：确定性墙厚带 + 只读叠加剪力墙识图 | 唯一接“按张读图”的工具。规则只认得成对的直墙线（墙线或墙层上的两点多段线，无编号），07/33 的 45 个墙柱、25 段墙、19 行墙表规则读出 0。识图任务 `structure.shear_wall_members`（每张图一次，sheet-pack/2 全量数据包，深度思考）在后台跑：开辅助的项目入库后按通用选图规则预热（标题含“墙”的平面或表，或含墙平面全部带号轴线、且标高在墙的范围内的平面），工具点到没读过的图时提交后台、本次返回规则结果和 `poll_after_s`。模型只给别名，尺寸、位置、核对全由代码做：编号文字、引线、轮廓或两条墙边线（整段画成闭合细长矩形的取其长边）、墙厚对墙身表、墙柱截面对墙柱表（表写了 b×h 时）、墙梁宽对墙梁表；核对通过的是“模型识别·已核对”，可凭所引句柄当图纸证据，其余是“待核对”线索；墙柱表画成截面大样（没有 b×h 文字）时，用大样里的尺寸标注（比例经两处以上标注互证）核对平面轮廓尺寸（`size_matches_detail`，只加核对、不剔除）。无编号的墙线由 `wall_cross_check` 跨图核对：取另一张图上已核对的墙（编号、墙厚、按带号轴线表达的中线与起止），按两图共有的带号轴线（至少两根，各轴线移位一致，在 5 mm 内）对位，走向、中线（10 mm）、墙厚（2 mm）都对上、且落在其起止范围内、只对上一个编号时标“模型识别·跨图已核对”（`cross_checked`），证据同时引本图墙线和来源图的编号/墙线/表行句柄；对不上的仍是线索，两图轴网不一致不对位，不读图层名。墙身与规则墙厚带合并为一致 / 仅模型 / 仅规则。 |
| `extract.table_extractor`（桩） | 不启用为工具 | 问题在编译层，由 D2 修。 |
| `extract.beam_extractor` | **启用**，确定性，只读，不调模型 | H1。改用运行时梁读取器（`cdm_ir.scene3d.sources.beams`），按跨每条一项：梁号与第几跨、b×h 及出处、两端轴网位置、梁顶/梁底标高及出处、支座、句柄、3D `component_id`；`drawing_ids` 必填、分页。编译期的梁带（BeamInstance）不再给模型。 |
| `extract.foundation_extractor` | **新建**，确定性，只读，不调模型 | H1。用运行时基础/楼梯/后浇带读取器：筏板（`read_marked_slabs`，含另一张图同轴位轮廓）、独立基础、集水坑、基础梁跨、柱下基础顶面（柱底为基础顶面的柱平面，柱逐根对基础顶面）、楼梯梯段与平台、后浇带；`kind` / `mark` 筛选、分页，句柄与 3D `component_id` 同上。楼梯、后浇带按提示词预算并入本工具。 |
| `extract.level_elevation` `extract.storey_height` `extract.vertical_system`（桩） | 不建，看 E1 | — |
| `extract.structure_schedule_row_extractor`（桩） | 不建 | 没有测到需求。 |
| 其余 14 个桩：`annotation_extractor` `area_note_extractor` `axis_extractor` `block_census_extractor` `dimension_extractor` `door_extractor` `index_bubble` `index_crossref` `legend` `line_bucket_extractor` `opening_sill_height` `opening_symbol_extractor` `wall_leaf_extractor` `window_extractor`，以及管理用的 `parser_pack_ground` | 不建 | 不为对称而建。多数属建筑专业或已有等价能力。 |

**其余**

| 族 | 处置 | 理由 |
|---|---|---|
| `compute.*`、`deterministic.compute.*`（5） | 不升级 | 模型不算数。 |
| `governance.validate`（1） | 不升级 | 校验器是用来查模型的，自己必须是确定性的。 |
| `workspace.compose`（1） | 不升级 | 本来就是智能体写草案的入口。 |
| `view.*`（15）、`ui.*`（12） | 不升级 | 展示与状态，没有语义子判定。 |
| **`assist.resolve`** | **新增** | U2、U3 共用的唯一辅助入口。 |

### 2.7 明确不做的事

- 不给 `plan.locate` 加模型重排。
- 不给审查结论加"第二个模型复核"。
- 不让模型做表格行列归属、主体几何关联。
- 不把图片转写的内容写进 Ground。
- 不为 `foundation` 269 条调模型。
- 不引入本地 OCR 作为转写器（tesseract 在 CAD 单线字体上不可用；macOS Vision 只在字母数字上可靠，且绑定平台）。
- 不在 Phase 1 做全量预热，先按需调用。

---

## 3. 统一的 LLM 辅助契约

### 3.1 一条硬规则

**写 Ground 的能力里不出现模型调用。** 辅助分成两类工具：

- **产生辅助的工具**：`assist.resolve`、`plan.read_images`。`deterministic=False`，类别 `workspace`，不在 `APPROVED_GROUND_WRITERS` 里，`emits` 不含 ground 字样。
- **读取辅助的工具**：`plan.read`、`plan.search`、`plan.locate`、`review.drawing_evidence_for_plan`、`review.findings.*`，以及 `extract.column_extractor`、`extract.slab_extractor`。它们保持确定性，只读已存的提案并叠加。写 Ground 的那两个提取器，写出的事实不含任何辅助值，叠加只发生在返回结果里。

好处：`spec.deterministic` 保持为真话；热路径工具的延迟不变；什么时候花预算由智能体决定并留痕。

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 第 3 节）：

- 写 Ground 的提取器可以读取全项目的解析数据（全项目骨架和证据索引），按登记的规则做跨图补全。这是确定性计算，不算模型调用，不违反本条。
- 模型调用仍然不出现在提取器里。按业主的模型设定（思考 MAX），它也不再同步跑在 `assist.resolve` 的工具调用里，而是在后台任务里运行，结果存成提案；`assist.resolve` 读取已存结果或提交后台任务（3.11 的更新）。
- 开启辅助的项目，图纸入库后的后台通读是默认行为。花费由项目设置和项目预算上限控制，仍然逐次留痕。

### 3.2 模块布局

```text
cdm_ir/llm/
  backends/openai_http.py      新：chat/completions 后端（urllib，无新依赖），支持文本和图片
  settings.py                  改：新增后端 "deepseek"、模型默认值、HTTP 超时
  provider.py                  改：分发到 HTTP 后端；LLMRequest.images；按 schema 校验；检查 finish_reason
  assist/
    contract.py                数据类与状态枚举
    verify.py                  确定性校验
    budget.py                  按截止时间和会话限量
    runner.py                  AssistRunner
    audit.py                   审计日志
    replay.py                  回放与脚本 provider
    config.py                  开关解析
    registry.py                任务注册表
schemas/llm-assist-output.schema.json

cdm_ir/disciplines/structure/assist/   图纸侧任务（提示词、版本、取值模式、case 构造）
cdm_ir/plan/assist_tasks.py            方案侧任务（图片转写）

cdm_ir/capabilities/
  assist_support.py            AssistServices：构造 runner、写提案流、组装信封块
  assist_tools.py              assist.resolve
  assist_overlay.py            只读叠加
  plan_image_tools.py          plan.read_images
```

`cdm_ir/llm/assist` 不依赖 Workspace 和能力层，只负责"请求 → 校验过的决定"。落库和信封由 `cdm_ir/capabilities/assist_support.py` 做。

任务模块可以放在别处，只要向 `registry.py` 注册。柱/板的 A1、A2 放在它自己的 `cdm_ir/disciplines/structure/extractors/readers/assist_tasks.py`（柱/板文档 WP-E）；`cdm_ir/disciplines/structure/assist/` 只放 U2 的任务。注册由 `assist_support.py` 在启动时显式导入完成，不靠导入副作用。

### 3.3 后端与 Provider 扩展

```python
# cdm_ir/llm/backends/openai_http.py
@dataclass(frozen=True, slots=True)
class HttpCompletion:
    text: str
    finish_reason: str
    usage: Mapping[str, int]
    latency_ms: int

def invoke_openai_http(
    *, base_url: str, model: str, messages: Sequence[Mapping[str, Any]],
    key_resolver: Callable[[], str], timeout_s: float, max_tokens: int,
) -> HttpCompletion: ...
```

固定参数（来自探针）：

- `response_format = {"type": "json_object"}`，消息里带 "json" 字样（探针均如此；去掉是否仍可用未测）。
- `thinking = {"type": "disabled"}`，`temperature = 0`。
- `finish_reason != "stop"` 或内容为空，一律按失败处理。
- 图片用 `image_url` 的 data URI；发送前铺白底、长边不超过 1600 像素。

`LLMProvider` 的改动：

- `LLMRequest` 加 `images: tuple[ImageInput, ...] = ()`；`LLMResponse` 加 `usage`、`finish_reason`、`latency_ms`。
- 图片的 sha256、提示词版本、后端参数都写进提示词信封，这样 `request_key` 的签名不用改。
- 给了 `output_schema` 就用 `jsonschema` 校验，不过就抛 `LLMProviderError`。
- HTTP 后端不需要工作目录，跳过 `_inside_refactor_root` 的路径检查（**假设**，WP0-1 首项验收）。
- cursor/codex 两条路径的行为不变。`tests/` 目前只有 6 个文件，没有覆盖 `cdm_ir/llm`，WP0-1 顺带补一条回归测试。

密钥：默认 `key_resolver` 在函数内惰性导入 `cdm_ir.vnext.credentials.resolve_api_key("file:deepseek")`（先环境变量 `DEEPSEEK_API_KEY`，再 `~/.cdm-ir/credentials.json`）。错误文本一律过 `redact`。密钥不进日志、缓存、审计和异常。

### 3.4 请求契约

**一个入口，两种任务写法。** 所有辅助调用都走 `AssistRunner.run`。任务模块实现下面的协议；共享层负责 JSON 与 schema 校验、超时、重试、缓存、审计，任务模块负责业务校验。

```python
class AssistTask(Protocol):
    task_id: str                       # 如 "structure.level_alias"
    prompt_version: str
    answer_schema: Mapping[str, Any]   # JSON Schema，客户端校验
    instructions: str                  # 固定任务说明

    def verify(self, answer: Mapping[str, Any], candidates: Mapping[str, Any]) -> list[AssistItemResult]:
        """逐条给出 accepted / abstained / dropped(原因)。只能用 3.6 的校验原语，不得修补。"""

outcome = runner.run(
    task,                    # AssistTask
    candidates,              # 只含 id、原文、图号、轴号等离散信息；出现坐标类键即拒绝
    budget=AssistBudget(timeout_s=20, max_calls=1),
    images=(),               # 仅图片转写任务使用
)
# outcome.status / outcome.items / outcome.meta{model, cache_hit, call_ref, prompt_hash}
```

- **写法一：自带 schema 的任务。** 回答形状由任务决定（分组、拆句、转写）。柱/板文档的 A1（标高名称归并）、A2（板说明例外条款）和本文的图片转写属于这一类。
- **写法二：闭集选择任务。** 共享层提供现成的基类 `ClosedChoiceTask`：统一的 case 形状、统一的输出 schema（3.5）、统一的校验（V2–V8）。U2 的三个子判定用它，任务模块只需要构造 case。

闭集选择任务的数据类：

```python
@dataclass(frozen=True, slots=True)
class AssistEvidence:
    evidence_id: str      # 提示词内的短别名 "e1".."eN"
    ref: str              # 真实引用，见下
    text: str             # normalise_text 之后的原文
    role: str             # subject | same_line | next_line | header | cell | heading
    meta: Mapping[str, Any]   # 只允许离散提示（行号、列号）；出现坐标类键即拒绝构造

@dataclass(frozen=True, slots=True)
class AssistOption:
    option_id: str        # "o1"..
    label: str
    value_policy: str     # none | verbatim | label_in_evidence

@dataclass(frozen=True, slots=True)
class AssistCase:
    case_id: str
    subject_ref: str
    question: str
    options: tuple[AssistOption, ...]
    evidence: tuple[AssistEvidence, ...]
    value_pattern: str | None     # 例：混凝土强度等级 r"C(15|20|25|30|35|40|45|50|55|60)"
    fingerprint: str              # sha256(任务, 提示词版本, subject_ref, 证据 ref+文本)
```

真实引用的四种形式：

- `ground:…@n`：Ground 事实的 `record_id`。
- `cad:<drawing_id>:<handle>`：某张图上的 CAD 实体。
- `plan:<inbox_entry_id>:<paragraph_id>`：方案段落。
- `plan-image:<sha256>`：方案图片。

提示词里只出现短别名，别名到引用的映射留在代码里。模型拿不到 handle，也就编不出看起来像 handle 的东西。两种写法都遵守这一条。

提示词用 `build_prompt_envelope(task_label, prompt_input)` 组装，内容是固定说明 + 候选 + 输出样例。

### 3.5 响应 schema

闭集选择任务统一用 `schemas/llm-assist-output.schema.json`，形状与现有裁决输出一致，多一个 `value_from`：

```json
{
  "task": "drawing.candidate_resolve",
  "decisions": [
    {
      "case_id": "c14",
      "option_id": "o2",
      "evidence_ids": ["e1", "e2"],
      "value_text": "P8",
      "value_from": "e2",
      "note": "不超过 40 字"
    }
  ]
}
```

自带 schema 的任务各用各的形状。图片转写（开放输出）：

```json
{
  "task": "plan.image_transcribe",
  "kind": "table | drawing | photo | logo | other",
  "rows": [["单元格文字", "…"]],
  "free_text": ["表格外的文字行"],
  "illegible": false
}
```

A1、A2 的回答形状见柱/板文档 5.1、5.2，本文不重复。

### 3.6 确定性校验规则

`cdm_ir/llm/assist/verify.py` 提供校验原语：候选封闭、数值逐字、文本子串、枚举、取值模式、禁用键。前四个直接复用 `task_runner.py` 里已有的函数。自带 schema 的任务在自己的 `verify` 里组合这些原语；闭集选择任务由基类按下表执行。

任何一条不过，该条决定**丢弃并记录原因，绝不修补**。

| 规则 | 内容 | 丢弃原因码 |
|---|---|---|
| V1 | 整体能解析且符合 schema | `invalid_output`（整次调用） |
| V2 | `case_id` 在请求里；重复出现则两条都丢 | `unknown_case` / `duplicate_case` |
| V3 | `option_id` 在该 case 的选项里 | `option_not_in_closed_set` |
| V4 | `evidence_ids` 非空且是该 case 证据的子集 | `evidence_not_in_closed_set` |
| V5 | `value_text` 归一化后是 `value_from` 那条证据文本的子串；数字走 `number_verbatim_supported` | `value_not_verbatim` |
| V6 | 有 `value_pattern` 时，取值必须整体匹配 | `value_pattern_mismatch` |
| V7 | 响应任何位置出现 `FORBIDDEN_KEYS` 里的键或坐标数组，整个响应作废 | `forbidden_content` |
| V8 | 选项要求"标签出自证据"时，标签文字必须出现在被引证据里 | `label_not_in_evidence` |
| V9 | 同一主体同一属性已有确定性取值且不同：保留提案，标 `conflicts_with_deterministic`，确定性值优先 | 不丢弃 |

规则来源：V3–V5、V7 与 `adjudication/runner.py` 的 `_validate_model_row` 等价。Phase 0 先在 `verify.py` 里实现并加等价测试，不动裁决层；Phase 2 再让裁决层反过来引用它。

**校验的边界（实测）**：V1–V8 能挡住编造的 id 和数值，挡不住"值是真的、关联是错的"。所以凡是关联类的结论（哪一行、哪个构件、哪个范围），要么由几何代码给出，要么只作为提案展示并在引用时降级为"需人工确认"（4.2）。对没有代码核对手段的关联任务，可选 `agreement="dual_model"`：`deepseek-flash` 与 `deepseek-v4-pro` 各跑一次，一致才采纳。目前没有任务启用它（U2-c 若上线会用）。同一模型重复采样没有用，温度 0 下两次输出完全相同（探针 5、6）。

**图片转写的规则**：无法逐字核对，所以不做"校验通过"的声明，改为：

- `kind` 必须在枚举里；`photo`、`logo` 不产出文字。
- 状态永远是 `proposed`，来源永远是 `llm_transcription`。
- 界面上原图与转写并排显示，供人工核对（4.3）。

### 3.7 结果类型与状态

```python
@dataclass(frozen=True, slots=True)
class AssistItemResult:
    item_id: str          # case_id、clause_id、分组序号等，由任务决定
    state: str            # accepted | abstained | dropped
    payload: Mapping[str, Any]       # 通过校验的内容（选项、取值、分组、范围等）
    evidence_refs: tuple[str, ...]   # 已从别名换回真实引用
    checks: tuple[str, ...]          # 通过的规则名
    drop_reason: str | None

@dataclass(frozen=True, slots=True)
class AssistOutcome:
    status: str           # 见下表
    task_id: str
    prompt_version: str
    items: tuple[AssistItemResult, ...]
    meta: Mapping[str, Any]   # model, cache_hit, call_ref, prompt_hash, usage, latency_ms
```

| `status` | 含义 | 对应现有 `standard_llm_meta` |
|---|---|---|
| `completed` | 全部批次返回并校验 | `completed` |
| `partial` | 部分批次失败或到截止时间 | `completed` + errors |
| `disabled` | 开关关闭 | `not_requested` |
| `unavailable` | 无密钥、provider 报错、读图自检失败 | `provider_unavailable` |
| `timeout` | 单次调用超时且没有可用结果 | `provider_unavailable` |
| `budget_exhausted` | 会话限量用尽，或一次调用都没来得及发 | `not_requested` |
| `invalid_output` | 响应不合 schema 或被截断 | `provider_unavailable` |

非 `completed`、`partial` 的状态下 `items` 为空，调用方按"没有辅助"处理。

### 3.8 存储层与记录状态

提案写入 Workspace 层的**独立流** `<project>/workspace/assist.jsonl`，用现有的 `WorkspaceStore` 类和记录模型，不与 `workspace/records.jsonl` 里的对象草案混在一起。

| 辅助结果 | 记录类型 | 关键字段 |
|---|---|---|
| 补回的取值 | `PropertyHypothesis` | `subject_ref`=候选的 Ground 引用；`property_name`；`value={"text": "P8"}`；`value_state="proposed"` |
| 闭集分类（是否相关、取值位置、主体） | `Claim` | `predicate="assist.<任务>.<问题>"`；`value`=选项标签；`basis="closed_option"` |
| 名称归并、条款拆解（A1、A2） | `Claim` | `predicate="assist.structure.level_alias"` 等；`value`=校验后的内容（分组、绑定的数值与轴线范围、条款拆出的量和范围） |
| 两个实体之间的关联 | `RelationDraft` | `relation_type`、`source_ref`、`target_ref`、`rationale`。目前没有任务用到，留作扩展 |
| 图片转写 | `Claim` | `subject_ref="plan-image:<sha256>"`；`predicate="plan.image_transcript"`；`basis="llm_transcription"` |
| 跨图通读（2026-11-10 增） | `Claim` 加 `PropertyHypothesis` | 判定和被选证据存 `Claim`（`predicate="assist.structure.whole_notes_read"`，`basis="closed_option"`）；代码从被选句子里取出的值存 `PropertyHypothesis`，`subject_ref` 为缺口主体的 Ground 引用 |
| 模型提出的缺口、指向通查、读适用范围（2026-11-10 增） | `Claim` | `predicate="assist.structure.gap_propose"`、`"assist.structure.pointer_scan"`、`"assist.structure.statement_scope"`；`evidence_refs` 为触发句；不带取值 |

所有记录：`origin=llm`，`status=proposed`，`evidence_refs` 为校验过的真实引用，`derivation_ref="assist-call:<id>"`，`validator_refs` 列出通过的规则，`stable_key="assist:<任务>:<fingerprint>"`。

- 弃权和丢弃的条目不落库，只进审计。再次请求会命中缓存，成本为零。
- 过期判定：叠加时用当前 case 重新算指纹，对不上就不展示。图纸修订后旧提案自然失效。
- 提案永远不改 Ground 事实上的 `decision_eligible`。`plan.cross_check` 继续只用确定性合格候选。
- 升级为正式事实只有一条路：现有的验证 + 提交流程，按 `commit/policy.py`，LLM 草案不会自动接受。

**假设**：`WorkspaceStore` 的 schema 接受 `plan-image:`、`ground:` 形式的 `subject_ref`。WP0-3 首项验收；不成立就改用同样基于 `AppendOnlyJsonlStore` 的专用 `AssistProposalStore`，对外接口不变。

### 3.9 信封字段

辅助状态放在 `data.assist`，不动信封外壳。DSH 的 `slimEnvelope` 不裁剪 `data`，模型和前端都能看到。

```json
"assist": {
  "status": "completed",
  "task": "drawing.candidate_resolve",
  "prompt_version": "dcr-1",
  "model": "deepseek-flash",
  "counts": {"requested": 24, "accepted": 21, "abstained": 2, "dropped": 1},
  "dropped_reasons": {"value_pattern_mismatch": 1},
  "cache": {"hits": 0, "misses": 1},
  "call_refs": ["assist-call:…"]
}
```

每个条目带来源，闭集取值：

- `deterministic`：代码从源文件得出。
- `llm_assisted`：模型辅助，id 和取值已由代码核对。与柱/板文档字段级的 `provenance: "llm_assisted"` 是同一个词。
- `llm_transcription`：图片转写，未核对。
- `cross_sheet`（2026-11-10 增）：代码从同一套图的别的图上得出，适用范围已由代码核对。不是模型结果。

候选卡片上的叠加块：

```json
"assist": {
  "origin": "llm_assisted",
  "status": "proposed",
  "verdict": "value_in_neighbor",
  "value_text": "P8",
  "evidence": [{"drawing_id": "84194", "handle": "82D00", "text": "P8"}],
  "checks": ["closed_ids", "verbatim", "value_pattern"],
  "proposal_ref": "hypothesis:…@1"
}
```

`plan.read` 的图片块：

```json
{
  "kind": "image",
  "image_id": "img:3f2a9c1b7d5e4a10",
  "paragraph_id": "…",
  "section": "1.3混凝土概况",
  "transcript": {
    "origin": "llm_transcription",
    "status": "proposed",
    "image_kind": "table",
    "rows": [["…"]],
    "free_text": [],
    "proposal_ref": "claim:…@1"
  }
}
```

没有转写时 `transcript` 为 `null`，另给 `transcript_status`：`not_run / disabled / unavailable / skipped_decorative / unsupported_format`。`reading_coverage.embedded_images` 改为 `not_transcribed / partially_transcribed / transcribed_by_model`，并给计数。

读取类工具（只叠加、不调模型）的 `data.assist` 是简化形状：

```json
"assist": {
  "status": "applied | not_run | disabled",
  "used_for": ["named_level", "slab_note_exception"],
  "proposal_refs": ["claim:…@1"]
}
```

`not_run` 表示没有可用的已存提案（从未运行，或提案已过期），此时 `next_hints` 指向 `assist.resolve`。

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 5.4）：`status` 增加 `running`，表示后台任务还没跑完、已完成的部分已经叠加；此时多一个 `job` 块（阶段、进度、预计剩余秒数），`next_hints` 不指向 `assist.resolve`。读取类工具的 `data` 增加 `gaps[]`（本图给不出或给不全的内容，以及每条的处理结果）。

`warnings` 新增代码：`contains_llm_assisted_items`、`contains_image_transcripts`、`assist_unavailable`、`assist_partial`。
2026-11-10 再增：`contains_cross_sheet_items`、`contains_conflicts`、`contains_llm_proposed_gaps`、`assist_running`。

**2026-11-11 更新**（已实现，`cdm_ir/capabilities/column_slab_tools.py`）：读取类工具的 `data.assist` 现为：

```json
"assist": {
  "status": "running | applied | not_run | not_applicable | disabled",
  "used_for": ["schedule_row_level", "column_type_level", "column_instance_level", "slab_note_exception"],
  "proposal_refs": ["assist:structure.level_alias:sha256:…@1"],
  "job": {"job_id": "assist-job:…", "state": "running", "done": 1, "total": 3, "eta_s": 95}
}
```

- `status` 取下列第一个成立的：
  - `running`：本次读到的任务有后台任务在排队或运行，不论在本进程还是本项目的另一进程。`job` 与 `assist.resolve` 的同形：
    - 本进程的任务：`job_id`、`state`、`done`/`total`，有时还有 `eta_s`、`run_s`；
    - 另一进程在跑：只有 `{"state": "running", "reason": "running_elsewhere"}`；
    - 多个任务：合为 `jobs`、`state`、`done`/`total`（本进程各任务之和）、`running_elsewhere`（另一进程在跑的个数）和最大的 `eta_s`。

    已存的提案照常叠加，所以 `used_for`、`proposal_refs` 可以不空。
  - `applied`：本页至少一处显示了提案。
  - `not_run`：本次读到的任务没有已存提案，或读取失败。只有这种情况、且读取没有失败时，`next_hints` 才指向 `assist.resolve`。多图的板页面按图提示；只要页面是 `running`（哪怕只是其中一张图在跑），其余 `not_run` 的图也不提示。
  - `not_applicable`：有已存提案，但没有一条落在本页的内容上，`next_hints` 不指向 `assist.resolve`。原因可能是别的图、轴范围外、别的柱表行，也可能是提案之间数值或建筑/结构性质不一致、被标为歧义。提案只在它自己说的位置成立（柱表行、视图标题及其轴范围），不按名称全局套用。
  - `disabled`：辅助关闭，没有接叠加读取器，或本页对应的任务在本项目没有开启（如默认关闭的 A2）。这时不指向 `assist.resolve`；页面上有该任务能补的内容时，`warnings` 里写一句中文说明，例如"本项目未开启板说明条款的模型辅助，这些条款保持未解析。"
- `used_for` 只列本页真正用上的用途，`proposal_refs` 只列这些用途用到的提案。柱子原来的单一用途 `named_level` 拆成了柱表行、柱类型、柱实例三项。柱实例卡上经所属柱表行列出的端点记为 `schedule_row_level`：那是柱表行的标高，不是这张卡自己的。
- 名称标高的辅助条目（`assisted_levels` / `assist_ambiguous`）：
  - 同一张柱实例卡上，本图图名的提案和所属柱表行的提案按端点与名称合在一起判断。数值或建筑/结构性质不一致时，只记一条 `assist_ambiguous`，逐条注明来源（"本图图名 …""03/07 柱表行 …"），哪条都不套用；一致时各自列出。
  - 经柱表行列出的条目带 `via: "schedule_row"`、`schedule_row`、`row_elevation`（该行标高段原文），以及本卡该端有数值时的 `card_end_m`。前端写成"所属柱表行（…）上端「…」"，并与本卡该端对照，一致或不同都写明。
  - 柱表行卡、柱类型卡上，同一端点的提案若只是在互不相交的轴范围上数值不同，按范围分别列出（每条带 `axes`，前端写"按轴范围分别为 …"），不算不一致。范围相接或相交、有的没写范围、或带分区时，仍是歧义。
  - 条目没说建筑还是结构标高时，前端写"性质未说明"。
- `running` 时工具不等待，也不提示调用 `assist.resolve`。`warnings` 里是一句不带代码前缀的中文，与 `assist.resolve` 的说法一致，例如："模型判读正在后台进行（1 个任务，模型请求 1/3）；本页只叠加了已存的结果，不必等待，也不必为此再调模型辅助判读，之后再查本工具即可看到新结果。"
  - 另一进程在跑时，括号里是"1 个由本项目的另一进程在判读"。
  - 不给预计秒数；卡片只显示"模型辅助判读进行中"，不倒计时。
  - 上面 2026-11-10 列的 `assist_running` 代码不再出现。
- 任务状态由 `assist_background.JobStates` 读取，经 `AssistServices.overlay()` 交给叠加读取器：
  - 它只持任务日志的路径和表选项，不持任务表；
  - 每次读取时加入本进程那张表：服务已打开就共用，否则开一张只读日志的表。然后读该任务键最近的任务；不在跑，就探测另一进程是否持有该键的锁。读完即释放；
  - 它不提交任务，不改调度，也不写日志。探锁时，若该键的锁文件不存在，会留下一个空的；
  - 后台关闭时没有任务状态。

### 3.10 缓存

- 复用 `LLMCache`，目录为项目内的 `cache/llm/`（`LLMProvider(cache_dir=…)`）。
- 键包含：提示词全文（含任务、提示词版本、case 指纹、图片 sha256）、schema、模型、后端参数。
- 始终传 `sample_index=0`。
- **缓存原始响应，每次读取都重新校验。** 校验规则升级后，旧缓存自动按新规则过滤。
- 缓存可以删，删了只是重新花钱；审计和提案不放在缓存目录里。

### 3.11 超时、预算、并发

| 项 | 取值 | 依据 |
|---|---|---|
| `assist.resolve` 工具超时 | 60 秒 | 24 条实测 3.9 秒 |
| `plan.read_images` 工具超时 | 60 秒 | 单图实测 0.7–2.2 秒 |
| 内部截止时间 | 工具超时的 75% | 超时后线程不会被杀，必须自己停 |
| 单次 HTTP 超时 | `min(20 秒, 剩余时间)`；连接 5 秒 | — |
| 每次工具调用的规模 | 最多 24 条 case 或 8 张图；按范围运行的任务最多 8 次模型调用 | 探针批量；A2 本项目 5 张图 |
| 工具内并发 | 4 | — |
| 进程级并发 | `CDM_IR_ASSIST_MAX_CONCURRENCY`，默认 4 | 智能体自己也在用同一个密钥；限流额度未知 |
| 重试 | 只对 429、5xx、网络超时重试 1 次，且剩余时间够；`finish_reason=length` 时把批次对半拆一次 | 温度 0 下重发同样的请求没有意义 |
| 会话限量 | 每会话最多 12 次辅助工具调用、累计 120 秒 | 防止弱模型反复调用；600 秒会话里占比可控 |

两个辅助工具都是 `read_only=False`，DSH 会独占执行，同一会话不会并行跑两个。

**2026-11-10 更新：思考 MAX 下的取值**（`docs/cross-sheet-completion-design.md` 3.6，依据是 47 次真实调用）。上表是关闭思考时定的，跨图任务按下表执行；`plan.read_images` 和候选消歧切换档位时照此重定。

| 项 | 取值 | 依据（实测） |
|---|---|---|
| 单次输出上限 | 131,072 | 单次最多用到 54,760 |
| 模型调用在哪里跑 | 后台任务。`assist.resolve` 只读取已存结果或提交任务 | 单次中位 115 秒，九成 233 秒，最长 314 秒 |
| 单次 HTTP 超时 | 600 秒；硬上限 900 秒 | 最长 314.5 秒 |
| `assist.resolve` 工具超时 | 60 秒不变；其中等后台结果最多 45 秒，等不到返回 `running` | 内部截止时间 75% 沿用 |
| 一次模型调用的规模 | 通读最多 24 个缺口；提缺口最多 5 张图；读适用范围最多 36 句 | 47 个缺口一次也能跑完，但有 3 题与分开问不同 |
| 并发、重试 | 不变 | 4 路并行 43 次，没有遇到限流，没有出现 `length` |
| 会话限量 | 12 次辅助工具调用不变；累计等待 180 秒（建议值）。后台任务的时间不计入会话。带 `poll_after_s` 的轮询不计入；会话等待 180 秒用完后不再给 `poll_after_s` | 一次等待最多 45 秒 |
| 项目预算（新增） | 每个项目版本的后台通读最多 40 次模型调用（建议值）：按图纸版本累计（重新入库即新版本），含已完成和在途的任务，每发一次请求计一次；用满就停，不再发请求，报 `budget_exhausted`（原因 `project_budget`），计数记在 `assist/budget.jsonl` | 估算用量 13–16 次 |

集成时要注意：现在同步跑在工具调用里的辅助（`plan.read_images`、候选消歧）切到思考 MAX 后，同样放不进 60 秒的工具超时，要一并改成后台任务，或者为它们另定档位。

**重启与多进程**（2026-11-11，INT-0）：
- 相关文件都在项目目录下：`assist/jobs.jsonl`（任务日志）、`assist/budget.jsonl`（项目预算计数）、`assist/calls.jsonl`（审计）、`assist/locks/`（任务锁）、`workspace/assist.jsonl`（已存提案）、`cache/llm/`（响应缓存）。重启不用清理。
- 一个项目只开一个桥接。预算计数只在任务表打开时读一次，之后每个进程只数自己的请求，两个进程一起跑可能超出项目预算。
- CLI 不预热，但在 CLI 里调辅助照样会起后台任务、计预算；桥接在跑时不要从 CLI 调。
- 进程被杀后，没跑完的任务下次打开时记为中断（`process_ended`），下次预热或调用时重新提交；已存提案和预算计数都还在，已经返回过的请求从缓存取，不再计预算。桥接正常退出（含 SIGTERM）时先停掉在途任务、记为中断，再退出。

### 3.12 降级

- 辅助失败**不让工具报错**。读取类工具照常返回确定性结果，`data.assist.status` 说明原因，`warnings` 带 `assist_unavailable`。
- `assist.resolve` 和 `plan.read_images` 自己不可用时返回 `empty`，`recovery_hint` 写"继续使用确定性结果，不要重试"。桥接层的重复调用保护会拦住第三次相同调用。
- 部分完成时返回已完成的部分，未完成的条目标 `not_attempted`。
- 读图自检：进程首次用图片前，发一张代码生成的小图（随机 4 位数字），读不回来就把读图标为不可用，24 小时内不再试。这是为了防住"模型静默丢图"（探针 3）。读图模型用白名单 `{"deepseek-flash"}`。

### 3.13 审计

`<project>/assist/calls.jsonl`，追加写，一次模型调用一行：

```json
{
  "schema_version": "1.0.0",
  "record_type": "AssistCall",
  "call_id": "assist-call:…",
  "at": "…",
  "project_ref": "…",
  "session_ref": "…",
  "action_id": "…",
  "capability_id": "assist.resolve",
  "task": "drawing.candidate_resolve",
  "prompt_version": "dcr-1",
  "backend": "deepseek",
  "model": "deepseek-flash",
  "request_hash": "sha256:…",
  "cache": "miss",
  "latency_ms": 3900,
  "usage": {"prompt_tokens": 3744, "completion_tokens": 852},
  "finish_reason": "stop",
  "status": "completed",
  "cases": 24,
  "accepted": 21,
  "abstained": 2,
  "dropped": [{"case_id": "c13", "reason": "value_pattern_mismatch"}],
  "image_sha256": []
}
```

- 不写提示词正文和密钥。原始响应在缓存里，按 `request_hash` 可取；提示词可由指纹重建。
- `CDM_IR_ASSIST_TRACE=1` 时把完整提示词和响应另存到 `assist/trace/<hash>.json`，仅用于排错。
- 同时发出现有的 `llm_call_started/finished` 事件。

追溯链：问题 → 证据 handle / 方案引文 → 提案（`proposal_ref`）→ 调用（`derivation_ref`）→ 提示词版本与模型 → 原始响应。

### 3.14 开关

| 层级 | 开关 | 说明 |
|---|---|---|
| 硬关 | `CDM_IR_REAL_LLM_DISABLED=1` | 现有开关，测试环境默认设 |
| 全局 | `CDM_IR_ASSIST=off / on` | 代码默认 `off`；验收后在启动脚本里打开 |
| 项目 | `settings/project.json` 的 `assist` 块 | `enabled`、`tasks.<任务名>`、`vision`、`text_model`、`vision_model`、`max_calls_per_session` |
| 任务 | 任务注册表里的 `enabled_by_default` | 新任务默认关，过了 5.2 的门槛才开 |

智能体不能通过参数改这些开关，它只能选择调不调。

### 3.15 模型选择

- 文本任务：`deepseek-flash`。快（2–4 秒），够用。
- 读图任务：固定 `deepseek-flash`。`deepseek-v4-pro` 不能用于读图。
- 关联类任务的双模型核对：第二个模型用 `deepseek-v4-pro`（实测 6.7 秒）。
- 内部调用的模型与智能体会话选的模型无关。会话切到别的模型，辅助仍按上面的规则走。
- 地址用 `cdm_ir/vnext/http_provider.py` 的 `DEEPSEEK_BASE_URL`，不另写一份。
- **2026-11-10 更新（业主决定）**：目标配置是 DeepSeek V4.1 Flash（即 `deepseek-flash`）、思考 MAX、输出上限 128K、上下文 1M。上面的"快（2–4 秒）"是关闭思考时的数字；思考 MAX 下文本任务单次中位 115 秒。实测 `high` 档在封闭选择类任务上答案相同、快 3–5 倍，是否对个别任务改用 `high` 由业主决定（`docs/cross-sheet-completion-design.md` 10.1 第 8 项）。工具内部调用怎样用档位，见下一条。
- **2026-11-11 更新：工具内部调用的档位（业主确认全部 MAX）**：辅助层的任务一律声明 `max`（任务声明的默认档位也是 `max`），每次请求显式传 `thinking`、`max_tokens`、`timeout_s`，不靠环境变量。MAX 单次中位约 115 秒，放不进任何工具的超时，所以辅助任务全部在后台任务里跑：`assist.resolve` 读取已存结果，或提交后台任务并返回 `running`；入库后预热。环境变量 `CDM_IR_LLM_HTTP_THINKING` 只影响显式传 `thinking="configured"` 的调用，不要在桥接进程里设置它。编译流水线原有 8 处不传档位的调用不是辅助任务，仍关闭思考。风险记录：三次实测里封闭选择、条款拆分、表格转写在关闭思考时更准，MAX 多出校验拦不住的错值；靠逐字校验、封闭选项、平面核对兜底，用金样持续监测。

### 3.16 提示词版本

- 每个任务模块有常量 `PROMPT_VERSION`（如 `dcr-1`、`pit-1`）。
- 提示词、输出 schema、校验规则任何一项变了都要升版本。
- 版本进缓存键、审计、提案的 `validator_refs`。
- 升版本必须重录回放样本并重跑指标，过不了门槛不合并。

### 3.17 测试用 provider

- `ReplayProvider(fixture_dir)`：按 `request_hash` 返回录好的响应；找不到就抛 `ReplayMiss`，测试直接失败，绝不联网。
- `ScriptedProvider(fn)`：单元测试用，专门喂对抗性输出（编造的 id、数字、坐标、越界选项）。
- 录制：`CDM_IR_ASSIST_RECORD=1` 加真实密钥，由工程师手动跑，样本默认存 `tests/fixtures/assist/replay/<任务>/<hash>.json`。目录是参数，柱/板的样本放在它自己的 `tests/fixtures/assist_replay/column_slab/`。样本里没有密钥。
- CI 只跑回放。

### 3.18 成本与延迟估算

按探针实测的 token 数推算。单价以 DeepSeek 当前价目为准，本文不估金额。

| 场景 | 规模 | token（输入 / 输出） | 墙钟时间 |
|---|---|---|---|
| 候选消歧，按需一次 | 24 条 | 约 3.7k / 0.9k | 约 4 秒 |
| 候选消歧，首期全量 | 266 条，12 批 | 约 42k / 10k | 4 并发约 15 秒 |
| 574 条全部（不建议） | 24 批 | 约 90k / 20k | 4 并发约 30 秒 |
| 图片转写，单张 | — | 0.5–0.7k / 0.03–0.25k | 0.7–2.2 秒 |
| 两份方案全部正文图片 | 32 张 | 约 20k / 5k | 4 并发约 15–20 秒 |
| 表头角色选择 | 一张表 | 约 1.5k / 0.6k | 2.2–2.7 秒 |
| A1 标高名称归并（未实测，按候选规模估） | 全项目 1 次，几十条短句 | 约 2–3k / 0.5k | 约 2–4 秒 |
| A2 板说明例外条款（未实测，按候选规模估） | 5 张图各 1 次 | 每次约 0.5–1k / 0.2k | 4 并发约 2–4 秒 |

缓存命中后以上全部为零。

**2026-11-10 更新：思考 MAX 下的实测**（`docs/cross-sheet-completion-design.md` 6.5–6.7、3.1）。上表是关闭思考时的数字。

| 场景 | 规模 | token（输入 / 输出，输出几乎全是思考） | 墙钟时间 |
|---|---|---|---|
| A1 标高名称归并（已实测） | 全项目 1 次，12 题 | 17.5k / 16–22k | 85–117 秒 |
| 跨图通读 | 24–27 个缺口，全套说明 937 句 | 46k（第二次起 44.7k 命中缓存）/ 37–43k | 204–251 秒 |
| 指向通查 | 全套 860 句 1 次 | 34k / 43k | 216 秒 |
| 模型提缺口 | 5 张图 1 次 | 5.6k / 26–28k | 147–160 秒 |
| 一个项目版本的后台通读，合计 | 约 13–16 次调用 | 约 0.2–0.3M / 0.35–0.55M | 4 路并发约 10–15 分钟 |

同一批 12 个探针输入，关闭思考合计 21.4 秒、输出 3,615 token；思考 MAX 合计 1,263.9 秒、输出 216,383 token。

---

## 4. 治理与智能体侧配合

### 4.1 与宪法、Ground 规则的关系

| 现有规则 | 本方案如何遵守 |
|---|---|
| Ground 的 producer 永不为 LLM | 辅助工具不是 Ground 写入者。靠依赖注入保证：`build_full_catalog` 只把 runner 交给 `assist.resolve` 和 `plan.read_images` 两个执行器，其余执行器（包括所有 Ground 写入者）最多拿到只读的叠加读取器。新增治理测试：拿到 runner 的能力必须 `deterministic=False`、不在 `APPROVED_GROUND_WRITERS`、`emits` 不含 ground；Ground 写入者在辅助开与关两种状态下写出的事实逐字节相同。 |
| 只建 Workspace 草案，不写 Ground 和账本 | 提案就是 Workspace 记录，`origin=llm`，`status=proposed`。 |
| 图纸事实、方案声明、模型结论、人工决定分开 | 来源字段闭集三值；提案不改 `decision_eligible`；转写不进 `plan_structure_claim`。 |
| 方案的值不回填图纸事实 | 方案侧提案的 `subject_ref` 只能是 `plan:` 或 `plan-image:`，图纸侧只能是 `ground:` 或 `cad:`，构造时检查。 |
| 每个结论可追溯到图号、图名、handle、方案引文 | 提案的证据是真实引用；3.13 的追溯链。 |
| 原始 DWG/DOCX 只读 | 图片从 docx 压缩包里读字节，不改文件。 |
| `no_media`、"image input or output" | 约束的是智能体回合。智能体仍然收不到任何图片，只收到带来源标注的文字。图片只在工具内部、经审计地发给模型。**这一点需要业主确认**（8.1），并建议把 L0 的措辞补一句以免歧义。 |

`cdm_ir/plan/claims.py` 里已有 `ImageCellClaimSource` 这个入口，可以把图片单元格变成方案声明。本方案**暂不使用**它：经它出来的声明会由 Ground 写入者盖上 `deterministic`，与"辅助结果不得写成确定性 Ground 事实"冲突。等有了人工确认流程，确认过的转写可以以 `origin=human` 走这个入口。

### 4.2 智能体怎么对待辅助结果

四条规则：

1. 辅助条目是线索，不是图纸事实。可以用来定位和排序。**例外**：识图结果经代码核对通过的（编号文字、引线、轮廓/墙线对得上，尺寸与本图表格一致；剪力墙工具里标“模型识别·已核对”，`verification: verified`；无编号墙经跨图核对的标“模型识别·跨图已核对”，`verification: cross_checked`），可以当图纸证据用，证据引用它底层的 CAD 句柄；没核对上的（“模型识别·待核对”）仍是线索。
2. 用辅助取值支撑问题时，证据要引用**底层的 handle 或方案原文**。取值已逐字核对过，底层证据里一定有。
3. 结论依赖"关联"（哪个构件、哪个范围）而这个关联来自辅助（不含第 1 条的已核对识图结果）时，问题类别用 `needs_confirmation`，或在理由里写明"范围为模型辅助判定"。
4. 辅助不可用时继续用确定性结果，并在结论里说明没做辅助复核。

**这些规则主要靠服务端落实，不靠模型自觉：**

- `review.findings.record` 在记录时自己判断并盖章 `assist_basis`（WP1-6）：
  - 证据引用的句柄属于已存的识图结果（`structure.shear_wall_members`）→ `kind: drawing_recognition`，每个被引构件一条，`status` 为 `verified`（模型识别·已核对，不强制 `needs_confirmation`）或 `unverified`（模型识别·待核对）。有句柄只出自待核对线索、而问题既不是 `needs_confirmation`、理由里也没写“范围为模型辅助判定”的，照常记录并返回警告 `assist_clue_basis`，要求按第 3 条改。盖章只读已存结果，不会触发识图。
  - 证据引用的事实靠确定性结果站不住（候选不合格，或柱/板事实里被引的字段未解出），而它上面有生效的辅助提案 → `drawing_assist_proposal`。
  - 方案锚点带 `image_id` → `plan_image_transcript`。
- 图片锚点的校验：`plan_anchor.quote` 仍然必须逐字出自方案正文（用图片前的引导句，如"1）混凝土结构各部位砼强度等级详见下表："）；新增可选的 `image_id`（必须是该方案的图片）和 `transcript_quote`（必须逐字出自**已存的转写**）。现在的实现会把出自图片的引文判为 `quote_not_found`，不改这里 U1 就走不通。
- 结果里的 `warnings` 和 `next_hints` 随工具返回，不占 persona。

**persona（现 3976 / 4096 字节，2026-11-11 INT-1 后）**：提示层一轮把它压到 3866 字节后，INT-1 做了两处改动，不加别的句子。

- 原文："嵌入图片未转写，不得称已读"（39 字节）；改为："图片只引 plan_read_images 的转写并标“图片转写·待核对”，未转写的不得称已读"（104 字节）。
- 【方案问句硬规则】提取器那半句后加"（其提示要求时可调 assist_resolve）"（45 字节）：提取器 not_run 时的 next_hints 指向它，预热完成后它读已存结果、不发请求。
- 其余细则全部放 L2 提示：新增 `assist.resolve.md`、`plan.read_images.md`，修改 `plan.read.md`、`review.findings.record.md`。

L2 提示要点：

- `assist.resolve`：何时用——候选带"未解出/不合格"且与当前问题相关时，传这些候选的 `fact_refs`（最多 24 个）；或者某个工具的 `next_hints` 明确给出了 `task` 参数时照着调。不要——对已合格的候选调用；全量翻页批量调用；自己猜 `task` 名；把提案说成图纸事实。
- `plan.read_images`：何时用——`plan.read` 的图片块显示 `not_run` 且该节与问题相关。不要——对 `skipped_decorative` 的图调用；把转写当原文引用而不带 `image_id`。

### 4.3 界面标注

| 位置 | 文件 | 改动 |
|---|---|---|
| 工具卡片 | `desktop/renderer/src/chat-dsh/envelopeView.ts`、`vendor/tool/GenericToolCard.tsx` | 有 `data.assist` 时加一行："模型辅助：采纳 n · 弃权 n · 剔除 n"，或"模型辅助未运行（原因）"。`plan.read` 带转写时显示"含图片转写 n 张"。两个新工具加中文标题"模型辅助判读""方案图片转写"。 |
| 问题列表与详情 | `desktop/renderer/src/display/FindingListPanel.tsx`、`FindingPopover.tsx` | `GET /review/findings` 的行带 `assist_basis`（status、label、category、mark、drawing_id）。详情的“模型识别”一节逐条列出所引构件，“模型识别·已核对”实线标签、“待核对”线索虚线标签；列表行在全部已核对时注“模型识别·已核对”，否则注“含模型识别线索”。来自图片转写的，详情里并排显示原图缩略图和转写引文，标"图片转写·待核对"。 |
| 画布标记 | `display/findingMarks.ts`、样式 | 有 `assist_basis` 的标记用虚线框，颜色仍按严重度。 |
| 对象属性、参数卡 | 已有 + 柱/板工具的结果卡 | `views/service.py` 已输出 `llm_inference`。柱/板工具里带 `provenance: "llm_assisted"` 的字段，界面标"模型辅助·待确认"（与柱/板文档待决问题 6 的建议一致）。 |

原图字节由桥接层新增一条仅供前端的路由提供，不经过工具返回，智能体拿不到。

---

## 5. 评测方法与防止"为升级而升级"

### 5.1 标注样本

放在 `tests/fixtures/assist/`，全部取自官方图纸和两份方案。

| 样本集 | 内容 | 规模 |
|---|---|---|
| G1 方案图片 | 两份方案的全部正文图片：人工标类别；表格类标出单元格文字 | 32 张，其中表格约 8–10 张 |
| G2 图纸候选 | 从 266 条首期范围里按提取器、属性、原因分层抽样，人工标正确选项和取值 | 120 条 |
| G3 说明页表格 | `84944` 强度等级表及另两张说明页的表 | 3 张表，行归属逐行标注 |
| G4 端到端审查 | 固定提问与期望问题清单 | 4 例，见下 |

G4 的四例：

1. 审查 1.3 混凝土概况 → 期望：基础顶至 7.750 以下柱、剪力墙 C40，方案强度表未体现。
2. 审查抗渗等级 → 期望：把图纸上的几处取值都列出来（`84944` 的 P8 注、`84194` 的 P8、`6D8D4` 的 P6 和 P8），适用范围说不清的归 `needs_confirmation`，不替图纸做裁决。
3. 审查钢筋连接 → 期望：能引用方案 `image8` 搭接表的内容，并带转写标注。
4. 审查"6) 掺合料"一段（已有一次真实运行记录可对照，那次在约 180 秒处超时结束）→ 期望：问题数不减少，耗时不超过 600 秒。

### 5.2 每项升级的指标和门槛

| 升级 | 失败模式 | 指标 | 上线门槛 | 砍掉条件 |
|---|---|---|---|---|
| U1 图片转写 | F1 | 类别准确率；等级和数值 token 的查准/查全；编造 token 数；一遍的请求数和耗时 | 类别 ≥ 95%；表格图 token 查全 ≥ 95%、查准 ≥ 98%；**编造 token = 0**；耗时按后台口径：后台串行，本方案一遍约 11 次请求（读图自检 1 次 + 6 张图第一遍 + 其中 4 张有字的第二遍）、约 5–10 分钟（INT-1 克隆实测：A1 1 次 + 图片 6 张，预热 511 s）；前台读已完成的图不发请求 | 样本上出现编造的等级或数值且改提示词一轮后仍有；或读图自检在生产连续失败 |
| U2-a 相关性 | F3 | 采纳决定的查准率；弃权率 | 查准 ≥ 95%；弃权 ≤ 20% | 查准 < 90% |
| U2-b 取值位置 | F4 | 带取值决定的查准率；补回条数 | 查准 ≥ 98%；D1 之后仍能净补回 ≥ 5 条 | D1 之后净补回 < 5 条（确定性已经够了，这一项就不要） |
| U2-c 适用主体 | F6 | 查准率 | ≥ 95% | 首周样本上 < 90%，直接不上线 |
| D1 拼接 | F4 | `explicit_value_not_found_in_source_clause` 条数（现 147） | 下降且无新增错误取值 | — |
| D2 表格 | F5 | 行归属准确率；`skipped_title` 页数 | 行归属 100%；强度表 8 行全对 | — |
| U3-A1 标高名称归并 | 柱表 56 行名称端点未解 | 采纳绑定的查准率；"楼梯屋面"是否给出两个带轴线范围的绑定；"基础顶面"是否不给绑定 | 查准 100%（样本小，逐条人工核对）；柱/板文档 9.3 的辅助项全部通过 | 出现错误绑定且改提示词一轮后仍有 |
| U3-A2 板说明例外条款 | 7 条例外条款规则不解 | 拆出的量、数值、范围的查准率 | 查准 100%（7 条逐条核对） | 同上 |
| E1 编译期任务 | 标高基准 0/17 等 | 各任务解出数；下游梁完整度（现 complete 243 / partial 391 / unresolved_profile 93） | 至少一项任务有可核对的净改善且无回退 | 无净改善则保持关闭，不再投入 |
| 端到端 | — | G4 期望问题召回；错误问题数；工具调用数；耗时 | 召回不降；错误问题不增；耗时 ≤ 600 秒 | — |

### 5.3 测量流程

1. **先测基线**：开关关闭，跑 G1–G4，存指标 JSON。
2. **再测开启**：真实模型跑一遍并录制回放。
3. **对比**：两份指标并排进 PR 描述。
4. **回归门**：CI 用回放跑 `pytest -m assist_golden`，指标低于门槛即失败；同一输入跑两次，输出必须逐字节相同。
5. **定期实跑**：每次升提示词版本，或每月一次，用真实模型重跑并更新回放。

### 5.4 四条纪律

1. 没有基线数字的升级不评审。
2. 新任务默认关闭，过门槛才开。
3. 上线后指标跌破砍掉条件，先关开关，一周内不能修复就删任务代码。
4. 能用确定性代码解决的部分，一旦确定性修复落地，对应的辅助任务重新测净收益，不够就下线（U2-b 就是按这条设计的）。

---

## 6. 分阶段路线图与工作包

规模：S ≤ 2 人日，M 3–4 人日，L 5–7 人日。

### 6.1 依赖关系

```text
WP0-1 ─┐
       ├─→ WP0-3 ─→ INT-0 ─┬─→ WP1-1 ─────────────┐
WP0-2 ─┘                    ├─→ WP1-2 ─────────────┤
                            ├─→ 柱/板 WP-E → WP-F ─┼─→ INT-1 ─→ WP2-1 / WP2-2 / WP2-3
WP1-3（独立，随时可开工）──────────────────────────┤
WP1-5（只依赖 3.9 的字段形状）─────────────────────┤
柱/板 WP-H ─→ WP1-6（审查问题的辅助依据）──────────┘
```

- WP0-1 与 WP0-2 可并行：WP0-2 用脚本 provider 开发，不等真实后端。
- 柱/板文档的 WP-A 到 WP-D、WP-G 不依赖本文任何工作包，可以立即开工。它的 WP-E 只依赖 WP0-2 的契约（3.4–3.7），契约一冻结就能按回放文件开发。

### 6.2 共享文件由集成通道统一改

以下文件多个工作包都要动，且另一位工程师正在改 `cdm_ir/capabilities/*` 的分页代码。**各功能工作包不直接改它们**，只交付自己新文件里的 `specs()` 和 `executors()`，由集成工作包（INT）单人串行合入：

- `cdm_ir/capabilities/catalog.py`
- `cdm_ir/capabilities/envelope.py`
- `cdm_ir/skills/specs/constitution.grounded.json`
- `desktop/dsh/plugins/cad-tools/src/catalog.ts`
- `desktop/dsh/fixtures/capabilities.dump.json`
- `desktop/dsh/plugins/cad-persona/src/sections.ts`

`plan_tools.py`、`plan_documents_tools.py`、`review_tools.py`、`review_findings_tools.py` 正在被分页工作修改；`cdm_ir/vnext/ports.py` 当前也有未提交的改动。涉及它们的改动（WP0-3、WP1-1、WP1-2、WP1-6 各有一小块）排在分页合并之后，且每个文件同一时间只归一个工作包。

**与柱/板文档的两处文件重叠，必须排队：**

| 文件 | 柱/板文档 | 本文 | 顺序 |
|---|---|---|---|
| `catalog.py`、`envelope.py`、`capabilities.dump.json`、L2 提示 | WP-F 接线 | INT-0、INT-1 | 分页合入 → INT-0 → WP-F → INT-1。建议这三步由同一个人做 |
| `review_findings_tools.py`、`l2_hints/review.findings.record.md`、`docs/review-findings-spec.md` | WP-H 审查证据（`object_refs`） | WP1-6（图片锚点、`assist_basis`） | 分页合入 → WP-H → WP1-6 |

其余文件两份文档互不重叠：柱/板的新代码都在 `extractors/readers/`、`column_slab_tools.py`、`sheet_entities.py` 等新文件里，本文的新代码都在 `cdm_ir/llm/assist/`、`cdm_ir/capabilities/assist_*.py`、`cdm_ir/plan/` 里。

### 6.3 工作包

#### Phase 0：公共底座

**WP0-1 HTTP 后端与 Provider 扩展（M）**

- 目标：`LLMProvider` 能走 DeepSeek，支持图片，按 schema 校验。
- 文件：`cdm_ir/llm/backends/openai_http.py`（新）、`cdm_ir/llm/settings.py`、`cdm_ir/llm/provider.py`、`tests/test_llm_http_backend.py`（新）。
- 接口：3.3。
- 验收（本地假服务器，不联网）：
  - 请求体含 `json_object`、思考关闭、温度 0。
  - 超时生效；`finish_reason=length` 和空内容报错。
  - 400 / 429 / 5xx 分类正确。
  - 异常文本和日志里搜不到密钥。
  - `CDM_IR_REAL_LLM_DISABLED` 生效。
  - cursor/codex 两条路径行为不变（新补一条回归测试）。
- 依赖：无。

**WP0-2 辅助内核（M）**

- 目标：契约、校验、预算、审计、回放。
- 文件：`cdm_ir/llm/assist/*`（新）、`schemas/llm-assist-output.schema.json`（新）、`tests/test_llm_assist_verify.py`、`tests/test_llm_assist_runner.py`（新）。
- 接口：3.4–3.7、3.10–3.13、3.17。
- 验收：
  - 对抗性输出逐条被丢弃，原因码正确：编造 id、越界选项、非逐字取值、模式不符、坐标键、重复 case。
  - 3.7 的七种状态各有测试。
  - 两种任务写法各有一个示例任务跑通（自带 schema、闭集选择）。
  - 缓存命中两次输出相同。
  - 到截止时间即停，不再发请求。
  - 回放找不到样本时测试失败。
- 依赖：无（用脚本 provider）。

**WP0-3 能力侧接入（M）**

- 目标：执行器能拿到辅助服务；`assist.resolve` 可调用；提案可落库、可叠加。
- 文件：`cdm_ir/capabilities/assist_support.py`、`assist_tools.py`、`assist_overlay.py`（新）；`cdm_ir/vnext/runtime.py`（目录布局加 `workspace_assist`、`assist_calls`）；`cdm_ir/vnext/ports.py`（构造 `AssistServices` 并传入）；`cdm_ir/skills/system_docs/l2_hints/assist.resolve.md`（新）；`tests/test_assist_capability.py`、`tests/test_assist_governance.py`（新）。
- 接口：
  - `build_full_catalog(..., assist: AssistServices | None = None)`。
  - `assist.resolve` 有两种输入，二选一：
    - `{fact_refs: [≤24]}`：对指定候选做判读，服务端按候选的 `extractor_id` 路由到任务，智能体不需要知道任务名。
    - `{task, drawing_id?}`：执行一个按范围运行的任务，`task` 是注册表里的闭集枚举（如 `structure.level_alias` 全项目一次，`structure.slab_note_clause` 按图）。不给 `drawing_id` 时处理所有待办的图，一次工具调用最多 8 次模型调用，超出的留给下一次。
  - 按范围运行的任务，候选由任务模块提供的纯函数构造（读 presenter view 和 Ground，不写任何东西）。
  - 返回值直接带上通过校验的提案及其证据，智能体不必再调一次原工具才能看到结果。
  - `assist_overlay.read(subject_refs | task_id, scope)`：只读，供确定性工具叠加。
- 验收：
  - 4.1 的治理测试通过。
  - Workspace 流接受四种记录（3.8 的假设在此验证）。
  - 开关关闭时返回 `empty` 加恢复提示。
  - 会话限量生效。
- 依赖：WP0-1、WP0-2。
- **2026-11-10 增量**（`docs/cross-sheet-completion-design.md` 的 X7）：`assist.resolve` 增加第三种输入 `{gap_ids: [≤24]}`；行为改为读取已存结果，或提交后台任务，最多等 45 秒，等不到返回 `running`；`assist_overlay.read` 支持按缺口编号读；返回值带 `gaps[]`；新增后台任务模块 `cdm_ir/llm/assist/jobs.py`；桥接层的重复调用保护不把上一次结果是 `running` 的调用算作重复。

**INT-0 集成（S）**

- 步骤见 6.5。只注册 `assist.resolve`。

#### Phase 1：三项升级

**WP1-1 方案图片转写（L）**

- 目标：U1 端到端可用。
- 文件：
  - `cdm_ir/plan/images.py`（新）：从 docx 取图片锚点、sha256、尺寸；确定性筛除页眉页脚图、过小的图、重复图、不支持的格式（WMF）。
  - `cdm_ir/plan/parse_docx.py`、`cdm_ir/plan/chapter_tree.py`：`ParsedPlan.image_anchors`。
  - `cdm_ir/plan/assist_tasks.py`（新）：转写任务。
  - `cdm_ir/capabilities/plan_image_tools.py`（新）：`plan.read_images`，输入 `{inbox_entry_id, image_ids: [≤8]}`。
  - `cdm_ir/capabilities/plan_tools.py`：`plan.read` 的图片块和覆盖率字段。
  - L2 提示：新建 `plan.read_images.md`，修改 `plan.read.md`；`tests/test_plan_images.py`；样本集 G1。
- 验收：5.2 的 U1 门槛；开关关闭时 `plan.read` 除新增的图片位置块和覆盖率计数外，其余字段与现在相同。
- 依赖：INT-0；`plan_tools.py` 的改动等分页合并。

**WP1-2 图纸候选消歧/补值（L）**

- 目标：U2 的 a、b 上线；c 先验证再决定。
- 文件：
  - `cdm_ir/disciplines/structure/assist/__init__.py`、`candidate_resolve.py`（新）：case 构造（相邻文字证据取自 presenter view，按几何算同行/续行）、选项、取值模式。同行/续行的判断用文字高度的倍数，不用绝对长度（本图 1 图面单位 = 100 mm，见柱/板文档 2.1）。
  - `cdm_ir/capabilities/review_tools.py`（`_drawing_candidate` 附叠加块）、`cdm_ir/capabilities/plan_documents_tools.py`（`rank_candidates` 的卡片附叠加块；排序不变）。
  - `tests/test_assist_candidate_resolve.py`；样本集 G2。
- 验收：5.2 的 U2 门槛；G4 第 2、4 例；`plan.cross_check` 的输出不因提案而变。
- 依赖：INT-0；两个现有文件的改动等分页合并。

**WP1-3 确定性先行修复（M，无 LLM）**

- 目标：D1、D2。
- 文件：`cdm_ir/disciplines/structure/extractors/general_rules.py`、`cdm_ir/spatial/table_extractor.py`、`cdm_ir/disciplines/structure/extractors/concrete_durability.py`、对应测试；样本集 G3。
- 验收：5.2 的 D1、D2 门槛；在 `/tmp` 的副本上重编译并对比候选数。
- 依赖：无。它会改变候选集合，所以 WP1-2 的 G2 标注要在它之后定稿。
- 注意：正式产物 `outputs/` 的重编译由构建负责人安排，不在本工作包内。
- **2026-11-10 增量**（`docs/cross-sheet-completion-design.md` 的 X1，已开工）：D1、D2 的几何部分先写成不做读写的纯函数，放在 `cdm_ir/spatial/text_layout.py`（`join_same_line`、`table_bands`），编译期和全项目证据索引共用，不出现两套读法。验收另加：01/33 强度表读成 6 行 5 列；P8 单元格按表格线落在第 1 行；三处斜线识别为"不适用"；`82B88` 与 `82D00` 拼成一句；保护层表的 C25、C35、C40 识别为表头。

**WP1-4 柱/板提取器（即柱/板文档的 WP-A 到 WP-H）**

- 文件归属、规模、验收全部以柱/板文档第 10 节为准，本文不重复。
- 与本文有关的只有它的 WP-E（辅助任务，M）：文件 `cdm_ir/disciplines/structure/extractors/readers/assist_tasks.py`、`tests/test_column_slab_assist.py`、`tests/fixtures/assist_replay/column_slab/`。本文接受这些路径，`ReplayProvider` 的样本目录是参数。
- WP-E 依赖：WP0-2 的契约。它的任务要能被 `assist.resolve` 执行，还需要 INT-0。

**WP1-5 前端标注（S–M）**

- 文件：4.3 表中列出的前端文件；`cdm_ir/vnext/server.py` 新增仅供前端的图片路由；前端桥接类型加 `assist_basis`。
- 验收：`envelopeView` 测试覆盖三种辅助状态；带 `assist_basis` 的问题显示标签和虚线框。
- 依赖：只依赖 3.9 的字段形状，可与 Phase 0 并行。

**WP1-6 审查问题的辅助依据（S）**

- 目标：问题可以锚定到方案图片；依据含辅助的问题由服务端盖章（4.2）。
- 文件：`cdm_ir/capabilities/review_findings_tools.py`、`cdm_ir/skills/system_docs/l2_hints/review.findings.record.md`、`docs/review-findings-spec.md`（增补小节）、`tests/test_review_findings_assist.py`（新）。
- 接口：`plan_anchor` 新增可选的 `image_id`、`transcript_quote`；记录新增 `assist_basis: string[]`。
- 验收：
  - 带 `image_id` 的问题能记录，`transcript_quote` 不是已存转写的子串时拒绝。
  - 两种盖章路径各有测试。
  - 不带新字段的调用行为不变。
  - G4 第 1、3 例端到端通过。
- 依赖：WP1-1；分页合并；柱/板 WP-H（同一文件，排在它之后）。

**INT-1 集成（S）**

- 注册 `plan.read_images`；persona 一处替换；全量回归。两个柱/板桩的启用由柱/板 WP-F 完成，排在 INT-1 之前。

#### Phase 2：门控项

**WP2-1 编译期任务试跑（S）**

- 目标：E1。只做实验和一页结论。
- 做法：`/tmp` 副本，`CDM_IR_LLM_BACKEND=deepseek`，排除平法标注。
- 产出：指标对比和"开/不开"的建议。

**WP2-2 预热（S，需业主同意花费）**

- 目标：方案上传后自动转写正文图片；图纸入库后自动跑首期范围的候选消歧，以及 A1、A2。
- 做法：新增独立的 playbook，在现有 `PLAN_INTAKE`、`INTAKE_PIPELINE` 之后触发，失败不影响入库。不把辅助步骤塞进那两个确定性 playbook。
- 理由：`plan.search` 只有在转写已存在时才能搜到图片里的内容。
- **2026-11-10 更新**：图纸侧的预热提前到跨图补全的模型第一批（`docs/cross-sheet-completion-design.md` 的 X7），并且是辅助开启时的默认行为，不再等 Phase 2。清单增加跨图任务：名称归并、指向通查、模型提缺口、通读、读适用范围、冲突读法。思考 MAX 下一个项目版本约 13–16 次调用，输入约 0.2–0.3M、输出约 0.35–0.55M token，墙钟 10–15 分钟；图纸不变不重跑。是否默认开启由业主决定（该文档 10.1 第 7 项）。

**WP2-3 裁决层反向引用校验规则（S）**

- 让 `adjudication/runner.py` 使用 `assist/verify.py`，消除两份规则。

### 6.4 与柱/板文档的接口对齐

柱/板文档第 5.4 节列了八条对共享机制的假设与需求。逐条答复如下。

| # | 对方的需求 | 本文的答复 |
|---|---|---|
| 1 | 一个入口，`assist.run(task_id, prompt_version, instructions, candidates, answer_schema, budget)`，返回 `status / answer / meta` | **接受。** 即 3.4 的 `AssistRunner.run(task, candidates, budget)`。A1、A2 用"自带 schema"的写法；返回的是逐条校验后的 `items`，不是整份 `answer`。`meta` 含 `model / cache_hit / call_ref / prompt_hash`。 |
| 2 | 缓存键含任务、版本、模型、候选与 schema；可注入假提供方或回放；有全局禁用开关 | **接受。** 见 3.10、3.14、3.17。 |
| 3 | 共享层管 JSON、schema、超时、重试；任务模块管业务校验；共享层提供四个校验器 | **接受。** `AssistTask.verify` 由任务模块实现，原语在 `cdm_ir/llm/assist/verify.py`。对方的 `verify_level_alias`、`verify_note_clause` 就是这个方法。 |
| 4 | 要一个"辅助提议"存放处：可引用、追加写可撤回、记录版本和丢弃条目、不与确定性事实同类型 | **接受，放在 Workspace 的独立流，不放 Ground。** `assist_ref` 就是提案的 `record_id`；撤回靠指纹过期和修订；丢弃条目在审计里。这同时回答了对方 7.3 和待决问题 6 的前半句。 |
| 5 | 同步还是后台 | **与对方的默认不同，见下。** |
| 6 | 入参 `assist: auto / off` | **去掉。** 开关由运行环境统一控制（3.14）。 |
| 7 | 是否复用 `LLMTaskRunner` 和现有提议信封 | **复用 `LLMProvider` 和 `LLMTaskRunner`，不用旧的提议信封。** 回答形状由任务自己的 schema 定。 |
| 8 | A1 与 `extract.storey_elevation_system`、编译期 `level_elevation` 重叠 | **同意只做一套。** A1 是唯一实现，提案存一份（2.5）。 |

**唯一需要对方改的地方：提取工具自己不调模型。**

对方的默认是"在工具调用内同步执行，单次不超过 20 秒"，并说明两种方式都能接。本文选另一种，理由：

- 两个提取器是 Ground 写入者，`CapabilityGroundWriter` 要求 `spec.deterministic` 为真。里面放一次模型调用，这个标记就成了假话。
- 提取工具的超时是 30 秒，规则计算加一次最长 20 秒的调用，首次调用很容易触发回退（对方风险 10 已经预见到）。
- A1 是全项目一次、A2 是每图一次，结果对所有后续调用都有效。它们天然是"做一次、存下来、大家读"的任务，不属于某一次提取调用。

具体做法：

1. `extract.column_extractor`、`extract.slab_extractor` 只做确定性计算并写 Ground，超时保持 30 秒。
2. 它们通过 `assist_overlay.read(task_id, scope)` 读取已存的 A1、A2 提案，在返回时合并展示：字段带 `provenance: "llm_assisted"` 和 `assist_ref`。Ground 事实本身不含辅助值（与对方 7.3 一致）。
3. 没有可用提案时，`data.assist.status` 为 `not_run`，名称标高保持未解，`next_hints` 指向 `assist.resolve`，参数是 `{task: "structure.level_alias"}` 或 `{task: "structure.slab_note_clause", drawing_id}`。
4. `assist.resolve` 执行任务、落库，并直接返回通过校验的绑定和条款。智能体当场就能用，下次再调提取器时叠加已经在了。
5. Phase 2 的预热（WP2-2）会在图纸入库后自动跑 A1、A2，届时首次调用也不需要多这一步。

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 3.3）：提取工具自己不调模型，这一条不变。变的是三处。第 2 步的叠加读取，范围参数增加"按缺口"。第 4 步：`assist.resolve` 读取已存结果，或提交后台任务并返回 `running`，不在工具调用里同步跑到底。第 5 步：预热提前，成为辅助开启时的默认行为（见 WP2-2 的更新）。

对方文档相应要改的三处：6.2 和 6.3 入参表去掉 `assist`；输出里的 `assist` 块改为读取类的形状（3.9）；WP-D 的执行器不接收 runner，只接收叠加读取器。

**其余约束（对方文档已满足，列出以备核对）：**

- 候选里只有 id、原文、图号、轴号，不给坐标。
- 模型的回答只引用 id；数值和范围文字必须是被引句子的子串。
- 几何关联（柱号与轮廓、区格判别、配筋归属）不交给模型。
- 关闭辅助或辅助不可用时，确定性事实逐字节相同。
- 每个辅助点单独过 5.2 的门槛。

集成时的一个已知坑：`desktop/dsh/plugins/cad-tools/src/invoke.test.ts` 拿 `extract.column_extractor` 当"未启用的桩"的例子，启用后这个测试要换例子。

### 6.5 公共集成步骤

每次新增或启用能力都按这个顺序：

1. 规格与执行器：在 `_catalog_specs()` 加 `(spec, "llm", True)`；在 `build_full_catalog` 的绑定表里加执行器。启用桩时把它从 `_EXTRACT_STUBS` 移出；写 Ground 的加入 `APPROVED_GROUND_WRITERS` 和 `envelope.py` 的 `LIVE_EXTRACT`。
2. 宪法三处同步：`constitution.grounded.json` 的 `allowed_capabilities`、Python 的 `CONSTITUTION_CAPABILITY_IDS`、TypeScript 的兜底清单（测试要求与 JSON 相等）。两个柱/板桩已在清单里，只需新增 `assist.resolve` 和 `plan.read_images`，78 → 80。柱/板工具另有技能规格和 L3 文档要改，见柱/板文档 8.6。
3. L2 提示：`cdm_ir/skills/system_docs/l2_hints/<id>.md`，含 `# when_to_use` 和 `# do_not`。
4. 信封提示：`envelope.py` 里的 `next_hints`。
5. 重新生成清单并校验：

   ```bash
   .venv/bin/python desktop/dsh/scripts/export-capabilities-dump.py
   .venv/bin/python desktop/dsh/scripts/export-capabilities-dump.py --check
   ```

6. persona：只做 4.2 的等量替换；`sections.test.ts` 的 4096 字节断言必须通过。
7. 前端：工具卡片中文标题。
8. 重启：桥接和 DSH host 都要重启（host 只在启动时选一次清单）。
9. 测试：Python 全量；DSH 插件测试；前端测试；`assist_golden` 回放。

命名检查：两个新 id 不含 `commit`、`shell`、`python` 等禁用片段，参数名不用 `path`、`file`、`code`，下划线形式唯一，长度不超过 64。

---

## 7. 可行性探针结果

共 12 次真实调用，密钥由代码从凭据文件读取，未打印、未落盘。探针脚本和日志在 `/tmp/cadh-arch/`，未写入项目。

| # | 探针 | 模型 | 设置 | 耗时 | 输入 / 输出 token | 结果 |
|---|---|---|---|---|---|---|
| 1 | 模型列表 | — | — | 0.14 秒 | — | `deepseek-flash`、`deepseek-v4-pro` |
| 2 | 读图：公司标志 | flash | 默认思考 | 1.76 秒 | 227 / — | 中英文逐字正确 |
| 3 | 读图：同一张 | v4-pro | 默认 | 4.95 秒 | 103 / — | HTTP 200，但回答"无法读取这张图片"；输入 token 明显偏少，**图片被静默丢弃** |
| 4 | 表格归属，25 个单元格 | flash | `json_object`，默认思考，上限 4000 | 23.45 秒 | — / 4000（全是思考） | `finish=length`，**内容为空** |
| 5 | 同上 | flash | 思考关闭 | 2.22 秒 | 1478 / 565 | JSON 合法；8 行全部通过 id 和逐字校验；**3 行类别归错** |
| 6 | 重复第 5 次 | flash | 同上 | 2.65 秒 | 同上 | 输出与第 5 次**完全相同** |
| 7 | 同上 | v4-pro | 思考关闭 | 6.7 秒 | — | JSON 合法；8 行通过校验；归错的行与 flash 不同 |
| 8 | 方案 `image4`（强度等级表） | flash | 思考关闭 | 2.24 秒 | 663 / 247 | 表格行忠实；**没有编造 C40**；等级 C15、C25、C35、P8 |
| 9 | `json_schema` 严格模式 | flash | — | 0.38 秒 | — | HTTP 400："This response_format type is unavailable now" |
| 10 | 候选消歧，24 条真实未解出候选 | flash | 思考关闭 | 3.9 秒 | 3744 / 852 | JSON 合法；24 条全部通过结构校验；人工复核见下 |
| 11 | 钢筋方案 `image8`（搭接要求表，CAD 字体） | flash | 思考关闭 | 1.59 秒 | 607 / 188 | 3 行 5 列，对照原图**全部正确**，含 `1.3laE`、`35d且≥500mm`、`≤25%`、`≤50%` |
| 12 | 钢筋方案 `image10`（现场照片） | flash | 思考关闭 | 0.69 秒 | 471 / 28 | 判为 `photo`，没有编造任何文字 |

**结论：**

- **读图**：`deepseek-flash` 支持，`deepseek-v4-pro` 不支持且不报错。读图调用必须固定模型并做自检。
- **延迟**：关闭思考后 0.7–3.9 秒（flash），6.7 秒（v4-pro）。开着思考不可用。
- **JSON 可靠性**：思考关闭的 7 次 `json_object` 调用全部直接可解析。`json_schema` 不可用，schema 必须在客户端校验。
- **可复现性**：温度 0 下同一请求输出相同。
- **校验的边界**：逐字校验对取值有效，对关联无效（第 5–7 次）。

**第 10 次的人工复核（24 条，由本文作者对照原文复核，未经结构工程师确认）：**

- 10 条"与该属性无关"、8 条"仅引用规范图集"、2 条"无法判断"：均合理。例如水平系梁那条不再被当成搭接长度。
- 4 条给出取值，其中 2 条正确：`84194` 抗渗等级 `P8`（来自同行相邻文字）；钢筋网片保护层 `25mm`（来自续行）。另 2 条如下。
- 1 条丢了比较算子：`La>=1000` 只给出 `1000`。算子应由确定性代码解析，不让模型给。
- 1 条语义错：把"护壁混凝土强度达到 3MPa"当成强度等级。`3MPa` 不匹配强度等级的取值模式，V6 会剔除。

**局限：**

- 样本量小：表格图 2 张、照片 1 张、候选 24 条。门槛要在 G1、G2 上重新确认。
- U2-c（适用主体）没有探针。
- 没测限流和并发上限。
- 发图前做了铺白底处理，未测不处理的效果。
- 第 10 次的提示词里证据 id 直接带了 handle，正式实现改用短别名（3.4），效果要重新确认。
- A1、A2 没有探针。

**本地 OCR 的评估（未用 API）：**

- tesseract 5.5（chi_sim）：在 CAD 单线字体上输出不可用，放大 3 倍也一样。
- macOS Vision：字母数字（C15、C35、"梁板C35"、"标高7.750以上"）可靠，CAD 字体的中文错乱；首次运行约 17 秒；只能在 macOS 上用。
- 结论：都不能当转写器。Vision 以后可以作为等级 token 的旁证，本期不做。

---

## 8. 风险与需要业主决定的问题

### 8.1 需要业主决定

| # | 问题 | 建议 | 不决定的后果 |
|---|---|---|---|
| 1 | **是否允许把方案里的图片发给 DeepSeek。** 现在方案文字已经在发，图片是新增的内容类型，包含标志、现场照片、平面布置图。同时宪法和 L0 写着不接收图像。 | 允许，限定为工具内部、有审计的调用；L0 的 `no_media` 补一句"工具内经审计的图片转写不在此限，产物以带来源标注的文字返回"。 | U1 不能做，方案里的表格图继续不可读。 |
| 2 | **辅助默认开还是关；是否做预热。** 按 3.18 估算，预热一个项目版本加两份方案大约多花 5–8 万 token 和半分钟后台时间。 | Phase 1 默认关，验收后按项目开；预热放 Phase 2，先看按需调用的实际使用情况。 | — |
| 3 | **依据含图片转写的问题怎么定级。** | 不强制降为 `needs_confirmation`，严重度照常；由服务端盖章，界面显示"图片转写·待核对"并排出原图。 | 若要求强制降级，G4 第 1 例的问题会以"需确认"而不是"图纸要求方案未写"出现。 |
| 4 | **是否要第二个读图模型作备份。** 现在只有 `deepseek-flash` 能读图，凭据里只有 deepseek 一个槽位。 | 先不要；读图自检失败就降级为不转写。若业主要求高可用，再配 DashScope 的密钥。 | 模型侧行为变化时 U1 会整体停用，直到修复。 |
| 5 | **D1、D2 需要重编译官方产物。** | 同意，在 `/tmp` 副本验证后由构建负责人重编译。 | U2 要替确定性代码兜底，花更多调用，且强度表的行范围拿不到。 |
| 6 | **图纸上同一属性多处取值不同、适用范围又不明确时怎么处理**（如抗渗等级 P8 与 P6 分处不同图）。 | 不让模型裁决；审查时归 `needs_confirmation`，把各处 handle 都列出来。 | — |
| 7 | **柱/板工具里的辅助是内联同步，还是分两步。** 柱/板文档默认内联同步（工具内调模型，20 秒上限）；本文要求分两步（提取器只读已存提案，模型调用在 `assist.resolve`）。两份文档在这一点上不一致，理由见 6.4。 | 分两步；Phase 2 预热后首次调用也不用多这一步。同时回答柱/板文档待决问题 6：提案放 Workspace 的独立流，不放 Ground。 | 柱/板 WP-D 的执行器签名和 WP-E 的调用方式定不下来；若选内联，Ground 写入者的 `deterministic` 标记不再属实，需要改治理规则。 |

**2026-11-10 更新**（第 2 项的预热成本）：表里"5–8 万 token 和半分钟"是关闭思考时的估算。按业主的模型设定（思考 MAX），一个项目版本的图纸侧后台通读约 13–16 次调用，输入约 0.2–0.3M、输出约 0.35–0.55M token，墙钟 10–15 分钟；图纸不变不重跑。是否作为辅助开启时的默认行为，见 `docs/cross-sheet-completion-design.md` 10.1 第 7 项，建议"是"。

### 8.2 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 关联类错误通过校验 | 提案里值对、主体错 | 关联由几何算；关联类提案引用时由服务端盖章；可选双模型一致 |
| 图片转写编造 | 错误的方案声明 | 永远标 `proposed`；原图并排；样本上编造 token 必须为 0；不进 Ground |
| 模型或接口行为变化 | 静默丢图、JSON 模式变化 | 读图自检；`finish_reason` 检查；客户端 schema 校验；回放回归 |
| 工具超时后线程继续跑 | 超时后仍在写提案、占并发 | 内部截止时间；每批前检查；HTTP 超时取剩余时间 |
| 与智能体抢限流额度 | 回合变慢或 429 | 进程级并发 4；429 只重试一次；会话限量 |
| 弱模型不调用或滥用辅助工具 | 收益落空或预算浪费 | `next_hints` 引导；会话限量；Phase 2 预热 |
| persona 字节超限 | DSH 测试失败 | 只做等量替换；细则进 L2 提示 |
| 与分页改动冲突 | 合并困难 | 共享文件走集成通道；四个被改文件排在分页合并之后，每个只归一个工作包 |
| 与柱/板工作包抢同一批文件 | `catalog.py`、`envelope.py`、清单、`review_findings_tools.py` 上互相覆盖 | 6.2 的排队顺序：分页 → INT-0 → WP-F → INT-1；WP-H → WP1-6。三步集成由同一个人做 |
| 分两步使弱模型漏调 `assist.resolve` | 名称标高、例外条款保持未解，结果正确但不完整 | `next_hints` 给出现成参数；Phase 2 预热；未解的条目明确计数，不会被当成已解 |
| Workspace 流不接受新的引用形式 | WP0-3 返工 | 首项验收即验证；备选专用存储，对外接口不变 |
| 提示词版本漂移 | 结果不可复现 | 版本进缓存键和审计；升版本必须重录并过门槛 |
| 密钥泄露 | 安全事故 | 只经 `resolve_api_key`；错误文本过 `redact`；测试搜日志和异常 |
| 样本量小导致门槛定错 | 上线后才发现不达标 | G1、G2 先建再开发；砍掉条件事先写明 |

### 8.3 尚未验证的假设

1. `WorkspaceStore` 接受 3.8 的四种记录和引用形式。
2. HTTP 后端可以绕开 `_inside_refactor_root` 的工作目录检查。
3. 4 并发在 DeepSeek 的限流之内。
4. 适用主体（U2-c）可以用"标签出自证据"的闭集做到 95% 查准。
5. 柱/板文档按 6.4 改三处：去掉 `assist` 入参；提取器不接收 runner；输出的 `assist` 块用读取类形状。其余七条两边已经一致。
6. A1、A2 的效果没有探针（12 次调用已用完）。它们的候选是几十条短句，规模小于探针 10，但查准率要在柱/板文档 9.3 的验收项上实测。
7. 桥接层的子智能体会话能解析到父会话（影响审计里的 `session_ref`，不影响功能）。
