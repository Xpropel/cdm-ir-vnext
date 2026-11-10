# 审查问题标注：工具与接口规格（v1，2026-11-10）

目标：模型审查施工方案时找到的“不妥之处”，能按图纸页面落到对应位置上显示（二维画布标框、按严重度配色、可点开看详情），模型能看到用户上传了哪些资料，并能把方案段落对应到图纸证据。

本文是后端、前端、DSH 三条实现线的唯一依据。字段名、枚举值、工具编号以本文为准。

## 0. 总原则

- 问题记录是模型判断，**不是 Ground 事实**：不写 Ground、不写 Ledger，单独存放，可撤回。
- **坐标只能由服务端从证据解析**：模型只能给 `drawing_id` + CAD `handles`（或 Ground `fact_refs`），任何工具的输入都不接受坐标。
- 方案原文引用必须能在方案中找到（服务端校验）；嵌入图片未转写，不能当作已读内容。
- 新工具一律无条件注册（导出清单时没有 index/inbox/display port，缺依赖时在调用时返回 `precondition_missing`）。
- 输入字段禁用：`path`、`*_path`、`file`、`filename`、`directory`、`code`、`command`、`cmd`、`shell`、`python`；工具 `purpose` 文本里不能出现单词 `command`。
- 工具编号不得含 `commit`、`shell`、`python` 段。

## 1. 枚举

严重度 `severity`（与 Word 批注的 严重/高/中/低 对应）：

| 值 | 中文 | 颜色 |
|---|---|---|
| `critical` | 严重 | `#e0283c` |
| `high` | 高 | `#f0582a` |
| `medium` | 中 | `#d99100` |
| `low` | 低 | `#8a94a6` |

类别 `category`：

| 值 | 中文 |
|---|---|
| `drawing_conflict` | 与图纸冲突 |
| `missing_in_plan` | 图纸要求方案未写 |
| `scope_mismatch` | 适用范围不符 |
| `plan_internal` | 方案内部矛盾 |
| `needs_confirmation` | 证据不足，需人工确认 |

## 2. 新增工具（5 个）

清洗后的工具名（DSH 中模型看到的名字）在括号里。

| 编号 | 模型看到的名字 | 读/写 | 并发 | 注册位置 |
|---|---|---|---|---|
| `review.findings.record` | `review_findings_record` | 写（非 Ground） | 独占 | `build_full_catalog`（需 inbox、presenter view、store） |
| `review.findings.list` | `review_findings_list` | 读 | 并行 | 同上 |
| `ui.reveal_findings` | `ui_reveal_findings` | 展示 | 独占 | UI 工厂，直接返回 envelope（仿 `ui.show_plan_check`） |
| `ui.catalog.documents` | `ui_catalog_documents` | 读 | 并行 | 方案侧（需 inbox + Ground index） |
| `plan.locate` | `plan_locate` | 读 | 并行 | 方案侧（需 inbox + Ground index + presenter view） |

五个编号同时加入三处宪章列表：`cdm_ir/skills/specs/constitution.grounded.json` 的 `allowed_capabilities`、`catalog.py` 的 `CONSTITUTION_CAPABILITY_IDS`、`desktop/dsh/plugins/cad-tools/src/catalog.ts` 的回退列表（三者必须完全一致）。

### 2.1 `review.findings.record`

用途（purpose 建议文本）：记录模型审查方案得出的问题，每条必须带方案原文引用和图纸证据（图号 + CAD handle / fact_ref / object_ref）；只写审查问题库，不写 Ground。

输入（闭合 schema）：

```json
{
  "inbox_entry_id": "inbox:reference:xxxxxxxxxxxxxxxx",
  "findings": [
    {
      "title": "方案未写明 BPB01 筏板厚度 600mm",
      "label": "筏板厚度",
      "severity": "high",
      "category": "missing_in_plan",
      "reason": "图纸 06/33 说明第 1 条写明筏板 C35、厚 600mm，方案只写“基础筏板属大体积混凝土”。",
      "suggestion": "补充 BPB01 编号、厚度和所在轴区。",
      "plan_anchor": {"paragraph_id": "…", "section": "3.1混凝土质量要求", "quote": "基础筏板属大体积混凝土"},
      "evidence": [
        {"drawing_id": "6D8D4", "handles": ["6B8DC"], "fact_refs": [], "note": "筏板混凝土等级C35，厚度为600mm"}
      ],
      "source_finding_id": null
    }
  ],
  "withdraw_finding_ids": []
}
```

约束：`findings` 0–20 条，`withdraw_finding_ids` 0–20 条，二者至少一项非空；`title` ≤ 60 字，`label` ≤ 16 字（缺省时由 title 截取），`reason` ≤ 400 字，`suggestion` ≤ 200 字，`quote` ≤ 200 字，`note` ≤ 120 字，每条 `evidence` 1–6 项；每项的 `handles`、`fact_refs`、`object_refs` 去重后各只解析前 12 个，多出的给警告并逐条列为 `ref_over_list_cap`（见 10.6）；单个引用超过 200 字符的略去（`ref_too_long`）。这些上限要同时写进 purpose/L2 提示（DSH 会剥掉 schema 里的长度约束，所以这三个列表在 schema 里不设 `maxItems`/`maxLength`，由服务端统一截断）。

服务端校验：
- `inbox_entry_id` 必须存在，否则 `not_found`。
- `quote`：去空白后必须是方案正文某段的子串（有 `paragraph_id` 时先查该段）；找不到则该条拒绝，原因 `quote_not_found`。
- `evidence[].drawing_id` 必须是已知图纸（也接受正式图号和 `drawing:<id>`）；`handles` 逐个在 presenter view 中解析出 bbox；`fact_refs`、`object_refs` 按第 10 节解析。一条证据一个框都解析不出来则该证据丢弃；整条问题没有任何可解析证据时拒绝，原因 `evidence_unresolved`（`plan_internal` 类别允许没有图纸证据）。
- 去重：`finding_id = "rf-" + sha256(project|inbox_entry_id|title|排序后的引用列表|quote)[:12]`。引用列表里每个 handle 记 `drawing:handle`；没有 handles 的证据项改记它的 fact_ref 和 object_ref，去掉 `@修订号`，即 `drawing:<stable key>`，事实重新抽取出新修订后 id 不变（带 handle 的问题 id 与以前相同；按事实 `source.handle` 画出框的证据项记的是该 handle）。已存在则视为更新（revision+1）。同一次调用里 finding_id 重复时，后一条拒绝（`duplicate_in_call`），不覆盖前一条。
- `withdraw_finding_ids`：写入新 revision，`status = "withdrawn"`。

输出 `data`：`recorded`（每条含 `finding_id`、`revision`、`title`、`severity`、`drawing_ids`、`resolved_handles`、`unresolved_handles`、`resolved_object_refs`、`unresolved_refs`、`unresolved_count`，列表被截断时加 `unlisted`）、`rejected`（`index`、`reason`、`title`、`detail`，有未解析引用时加 `unresolved_handles`、`unresolved_refs`、`unresolved_count`、`unlisted`，以及 `dropped_evidence`）、`withdrawn`、`withdraw_unknown`、`open_count`。列表上限见 10.6。一条都没记录也没撤回时返回 `invalid_args`，`error.details` 为 `{rejected_count, withdraw_unknown}`，逐条原因在 `data.rejected`。

### 2.2 `review.findings.list`

输入：`{inbox_entry_id?, drawing_id?, severities?: [..], status?: "open"|"withdrawn"|"all"（默认 open）, limit?: 1–50（默认 20）}`。

输出 `data.findings`：卡片 `{finding_id, title, label, severity, category, reason, suggestion, plan_anchor{section, quote}, evidence:[{drawing_id, drawing_title, drawing_number?, handles, fact_refs, object_refs, components, box_count, note}], recorded_at, status}`，不含坐标；`components` 是构件名列表（如 `["柱 KZ-1"]`），`box_count` 是该图上的框数，只有框没有 handle 的证据项也能看出画了什么。另给 `counts`（按严重度、按图纸）。

### 2.3 `ui.reveal_findings`

用途：把已记录的问题在对应图纸上标出来（切到该图、按严重度画框、缩放到问题位置）。只改界面，不改数据。

输入：`{finding_ids?: [..] (≤20), drawing_id?: "6D8D4", focus_finding_id?: "rf-…", overlay_mode?: "replace"|"append"（默认 replace）}`，`finding_ids` 与 `drawing_id` 至少给一个。
- 只给 `drawing_id`：显示该图上全部 open 问题。
- 给 `finding_ids` 未给 `drawing_id`：目标图纸取第一条问题的第一份证据所在图。
- 无坐标字段。

行为：从问题库取出问题 → 取目标图纸上的证据框 → 计算 `focus_bbox`（聚焦问题或全部框的并集，四周留白至少 25%、最小边长为图框短边的 4%，夹在图框内）→ 发展示指令（见第 3 节）。前端未连接时返回 `display_state = "blocked"`、`reason_code = "frontend_not_connected"`，问题照样已在库中。

输出 `data`：`{display_state, reason_code, drawing_id, drawing_title, revealed:[{finding_id, label, severity, box_count}], skipped:[{finding_id, reason}]}`。

### 2.4 `ui.catalog.documents`

用途：列出当前工程里用户上传的资料（施工方案等）和图纸集概况，回答“我上传了什么、你在看哪份”之前先调用。

输入：`{}`。

输出 `data`：

```json
{
  "plans": [{
    "inbox_entry_id": "…", "original_name": "混凝土工程施工方案.docx", "stored_name": "file.docx",
    "title": "…", "sha256": "…", "bytes": 1126965, "received_at": "…", "media_type": "…",
    "intake_status": "ingested|pending|failed", "intake_error": null,
    "section_count": 0, "paragraph_count": 0, "table_count": 0, "image_count": 0,
    "images_transcribed": false, "fact_ref": "…"
  }],
  "drawing_set": {"sheet_count": 33, "hint": "图纸清单用 ui.catalog.sheets"},
  "counts": {"plans": 1, "ingested": 1}
}
```

清单按 `entry_id` 去重（同一文件重复上传只列一次）；表格数、图片数按需计算并按 sha256 缓存；`images_transcribed` 恒为 false。

### 2.5 `plan.locate`

用途：把方案某段原文对应到图纸上的候选证据（图号、图名、原文、handle），只给候选，不下结论。

输入：`{inbox_entry_id, paragraph_id?, query?, drawing_ids?: [..], limit?: 1–20}`，`paragraph_id` 与 `query` 至少一个。

输出 `data`：`{plan:{paragraph_id, section, text}, candidates:[{drawing_id, drawing_title, fact_ref, property, value, raw_text, handles, match}]}`；`match` 取 `term`（术语/构件号命中）或 `literal`（原文数字/文字命中）。不输出数值置信度。

## 3. 展示指令 `reveal_findings`

`display.py` 的 `DISPLAY_ACTIONS` 增加 `reveal_findings`。载荷（服务端生成，坐标为 DWG 世界坐标，y 向上，与 presenter view 的 bbox 同一套数）：

```json
{
  "action": "reveal_findings",
  "request_id": "display:<session>:<turn>:<call>",
  "session_ref": "…", "turn_id": "…", "call_id": "…",
  "project_id": "official-structure",
  "drawing_id": "6D8D4", "resolved_title": "水池处筏板基础底板配筋图",
  "region_id": null, "render_kind": "sheet",
  "overlay_mode": "replace",
  "items": [{
    "finding_id": "rf-…", "label": "筏板厚度", "title": "…",
    "severity": "high", "category": "missing_in_plan",
    "reason": "…", "suggestion": "…",
    "plan_quote": "…", "plan_section": "…", "plan_title": "混凝土工程施工方案",
    "boxes": [[45277.4695, 149649.8138, 45348.2283, 149656.8335]]
  }],
  "focus_finding_id": "rf-…",
  "focus_bbox": [45200.0, 149600.0, 45420.0, 149700.0]
}
```

注意：字段叫 `overlay_mode`，不能叫 `mode`（`mode` 已被 `set_display_mode` 占用）。

## 4. 界面状态（UI state 1.3.0）

`/ui/state` 新增可选块 `finding_overlay`，schema 版本升到 `1.3.0`（后端接受 1.0.0–1.3.0，并像 `plan_check` 一样做 carry-forward）：

```json
"finding_overlay": {
  "drawing_id": "6D8D4", "visible": true,
  "shown_finding_ids": ["rf-…"],
  "active_finding_id": "rf-…",
  "revealed_request_id": "display:…"
}
```

`shown_finding_ids` ≤ 50，不得内嵌问题内容。后端必须先支持，前端才能上报 1.3.0。

## 5. HTTP 接口（给渲染端用，只读）

- `GET /api/v1/projects/<p>/review/findings?drawing_id=&inbox_entry_id=&status=open`
  返回 `{"project_id", "drawing_id", "findings":[…]}`；每条为第 3 节 `items` 的字段，加 `inbox_entry_id`、`recorded_at`、`status`、`evidence:[{drawing_id, drawing_number, drawing_title, handles, fact_refs, object_refs, components:[{ref, label}], note, boxes}]`（由 `findings_store.finding_http_row` 生成）。带 `drawing_id` 时 `boxes` 只含该图的框；不带时返回全部问题，前端按 `evidence[].drawing_id` 分组。
- `GET /api/v1/projects/<p>/documents`：与 `ui.catalog.documents` 的 `data` 相同。
- `GET /api/v1/capabilities` 不带 `project_id` 时返回与导出清单相同的权威注册表行（不再 400），供 DSH 启动时拉实时清单。
- 上传沿用现有 `POST /api/v1/projects/<p>/inbox`（multipart 字段 `file`）。

## 6. 存储

- 路径：`.runtime/desktop-projects/<p>/review/findings.jsonl`（`ProjectLayout.review_findings`，`ensure_space` 建目录）。
- 追加写，按 `finding_id` 取最新 revision；文件锁（桥接是多线程）。
- 记录字段：`schema_version "1.0.0"`、`record_type "ReviewFinding"`、`finding_id`、`revision`、`status`、`origin "llm"`、`provenance`（`model_review` 或 `imported`）、`project_ref`、`session_ref`、`recorded_at`、`inbox_entry_id`、`plan_title`、`severity`、`category`、`title`、`label`、`reason`、`suggestion`、`plan_anchor{paragraph_id, section, quote}`、`evidence[{drawing_id, drawing_title, handles, fact_refs, object_refs, components[{ref, label}], note, boxes}]`、`source_finding_id`。旧记录没有 `object_refs`/`components`，读出时按空列表处理。
- 工具声明 `emits=("ReviewFinding",)`，不得出现 ground/ground_fact。

## 7. 前端行为

- 收到 `reveal_findings`：激活整张图（`render_kind=sheet`）→ 写入揭示项 → 打开标注层 → 缩放定位；该动作不触发 `clearInteraction`。
- 缩放定位由前端按框计算，可视区域要扣除打开的左右抽屉：先尝试把所有揭示框一起框入；在扣除抽屉后的区域里、以不小于“适应窗口”的缩放放不下时，只框入最严重的一项（严重度相同时才按 `focus_finding_id`）。四周留白 40%，聚焦框短边不小于图框短边的 18%，并且至少保留约四分之一图宽可见。`focus_bbox` 只在揭示项都没有框时作为回退。
- 全图视图不记录区域：会话只保存真实存在的工作区编号，恢复会话时遇到未知区域回退到整张图。
- 分页工具（`plan.read`、`plan.list`、`plan.search`、`plan.locate`、`review.drawing_evidence_for_plan`、`review.full_plan_against_drawings`、`review.findings.list`）超过每页上限时截断到上限并给中文提示，不报错。
- 任何图纸加载完成后，按图拉取已存问题（缓存，404/405 视为不可用）并显示；标注层默认打开，画布上有“问题标注”开关。
- 标注在屏幕坐标层绘制（整图缩放时也看得清）；框按严重度配色，配小标签“高 · 筏板厚度”，标签依次尝试放在框的上方、下方、左侧，避开其他框和标签；只有标签可点（`stopPropagation`），框本身不拦截平移和点选。
- 问题分组标题和详情里的图纸用正式图号加图名（如“06/33 水池处筏板基础底板配筋图”）；HTTP 问题行的 `evidence[]` 应带 `drawing_number`（待后端补齐）。
- 点标签弹出详情：标题、严重度、类别（中文）、理由、方案原文引用和章节、建议、证据图元；“在方案中定位”按钮调用 `focusPlanQuote`。
- 左侧抽屉新增“问题”页签：按图纸分组列出全部 open 问题（图号、图名、严重度），点击即切图、聚焦并弹出详情。
- “文件”页签新增“上传施工方案”按钮（.docx），上传后刷新资料并显示入库状态。
- 只在 Canvas2D 判定对齐（`aligned`）时画框；不对齐则提示“标注位置可能不准”。

## 8. 一并修复的现存问题

后端：
1. `wrap_empty(..., counts=...)` 在 `plan.read` 和 `review.drawing_evidence_for_plan` 中抛 TypeError（空页变运行错误）。
2. `plan.read` 的 `section_path` 输入键被安全规则一律拒绝，改名为 `section`（同步 L2 提示）。
3. DSH 会话投影 `_dsh_tool_name` 存的是下划线名，改为按注册表把下划线名映射回带点编号。
4. 后台方案入库失败被吞掉：记录入库状态与错误，供 `ui.catalog.documents` 报告。
5. `GET /capabilities` 无 `project_id` 时返回权威注册表（见第 5 节）。

DSH：
6. cad-tools 只有在有 project id 时才拉实时清单：去掉该条件，加 5 秒超时和一次重试，退回本地清单时打警告。
7. 名称统一：导出 `sanitizeToolName`，在 `cad-tools-frozen.json` 写下划线名到带点编号的对照表；`restrict-tools` 的 `intended` 用下划线名；给模型看的工具说明和返回文本里的带点编号改写成下划线名（避免模型照着提示调用带点名报 UNKNOWN_TOOL）。
8. 渲染端工具卡 `GenericToolCard` 按带点编号查样式，实际拿到下划线名：先归一化再查；新工具配中文标题和读/写分类。
9. 人设：方案问答硬规则放行审查流程用到的工具；删掉写死的工具数量；修正 `plan_intake`、`show_plan_check` 的写法；控制在字节预算内（必要时有意识地调预算并改测试）。
10. 4 个失败的 DSH 测试修好；TS 回退宪章列表与 JSON 一致。
11. `dev.sh` 启动宿主前检查清单新鲜度，过期就重新生成。

前端：
12. 方案高亮回退把 `activeObject.object_id` 设成 fact ref 或 `plan-locate`，桥接要求 `cad-entity:{d}:{handle}`，会导致 `/ui/state` 400 重试；改为只用标注层/高亮框，不伪造 activeObject。

## 9. 测试与验收

- Python：`.venv/bin/python -m unittest discover -s tests -v`；新增问题库、记录校验、揭示指令构造、资料清单、方案定位、HTTP 路由的单元测试（用临时目录，不碰真实 `.runtime` 与 `outputs`）。
- 清单：`.venv/bin/python desktop/dsh/scripts/export-capabilities-dump.py` 后 `--check` 通过。
- 渲染端：`cd desktop && node --no-warnings --test 'renderer/src/**/*.test.mjs' && ./node_modules/.bin/tsc -p tsconfig.json --noEmit`。
- DSH：`cd desktop/dsh && npm test`（或对各 `*.test.ts` 用 `node --test`）。
- 验收场景：上传原版混凝土方案 → 模型记录 06/33 上 BPB01 相关问题（6B8DC、A8257 等）→ `ui.reveal_findings` 后 06/33 自动打开、框住对应说明行、标签可点开；切到其他有问题的图纸同样显示。

## 10. 证据引用结构构件（WP-H 增补）

补充 `review.findings.record` 证据项的解析规则（`cdm_ir/review/evidence_boxes.py`：`resolve_evidence_boxes`，以及一次调用共用一个的 `EvidenceResolver`）。输入新增可选的 `object_refs`；坐标仍只由服务端解析，模型不传坐标。

### 10.1 哪些事实能给坐标

只有已批准的图纸侧确定性写入方写的事实和 presenter view 的 handle 能画框。

记录信封三项必须都有且相符，缺一项就不画（`fact_not_drawing_evidence`）：

- `record_type` 为 `GroundFact`；
- `origin` 为 `deterministic` 或 `parser`；
- `producer` 是批准的写入方：图面几何为 `building-model-importer`；其余为 `evidence_boxes.DRAWING_SIDE_WRITERS` 与 `catalog.APPROVED_GROUND_WRITERS` 的交集（`approved_drawing_writers()`，每次调用时读取）。`DRAWING_SIDE_WRITERS` 是 `extract.annotation_object_end`、`extract.axis_grid`、`extract.column_extractor`、`extract.column_schedule_table`、`extract.door_window_schedule_extractor`、`extract.pingfa_beam_mark`、`extract.region_extractor`、`extract.section_index_reconcile`、`extract.sheet_census`、`extract.slab_extractor`、`extract.storey_elevation_system`、`extract.structure_specialist_ground`、`extract.title_block_extractor`。其中 `extract.column_extractor`、`extract.slab_extractor` 要等加入 `APPROVED_GROUND_WRITERS` 后才生效，在那之前它们写的事实不画框。
- 另外，有 `source_role` 时须为 `drawing`。

按 kind 分三类：

- 图纸事实：`structure_extraction_candidate`、`structure_fact_candidate`、`structure_review_candidate`、`column_instance`、`schedule_row`、`slab_field`、`slab_panel`、`slab_instance`，按 10.2 取框。
- 点选命中事实（`ui.selection.resolve` 的 ground_fact 命中）：`axis_source`、`axis_member`、`annotation_group`、`pingfa_mark`、`index_link`。只在它的图元所在的图上、只用它自己写明的 handle 画框（`handle`、`handles`、`cad_entity`、`cad_entities`、`evidence_refs`，块内 `1F/6CBC7` 取末段，指向别的图的 `cad-entity:` 跳过），按 10.5 成簇；它携带的 `bbox` 从不画（轴线的外包可横跨整张图）。所在图按 `value.drawing_id`、`source_drawing`、`source_sheet_ref`，再按 `cad-entity:<图>:` 的图取，不用 `scope.drawing_ref`（那是抽取器运行的图，如 `index_link` 的核对图）。`schedule_row` 也按这个顺序定所在图。
- 图面几何：`cad_geometry_profile`，由 `building-model-importer` 写入；无论直接引用还是经 `object_refs`，都只用它的 CAD handle 画框（10.4），它的 `bbox` 从不画。

批准写入方写的其他 kind（`axis_grid` 整套轴网、`sheet_region`、`title_block` 等）是图纸事实但不画框，原因 `fact_kind_not_boxed`，只略去这一条。方案（`plan_*`，`source_role` 为 `scheme`）、资料箱、workspace / assist（`origin` 为 `llm`）以及审查问题记录都不能给坐标，原因 `fact_not_drawing_evidence`。`value.publication_status = "withdrawn"` 的事实略去，原因 `fact_withdrawn`（实时形状：状态在 `value` 上，内容在 `value.candidate` 里）。

修订：被引用的修订按它的 stable key 的最新修订判断（`GroundIndex.latest_record_ids`，每个 key 一次 `record_id` 唯一索引上的范围查找，整次调用一次）：

- 最新修订已撤回：`fact_withdrawn`；
- 最新修订的位置不同（所在图、`source.handle`、`source.bbox`、`display_bbox`、`occurrences`，以及点选命中事实、柱表行、图面几何写明的 handle），或最新修订本身不能画框：`fact_superseded`，未解析行带 `current_ref`（最新修订的 ref）。不自动改用新修订画框：问题是模型按它读到的那个修订判断的，不能悄悄换成它没读过的内容；
- 位置相同：照常按被引用的修订画框。
- 没有 `latest_record_ids` 的索引按被引用的修订处理（与以前相同）。

对共用 `resolve_evidence_boxes` 的抽取器：签名与读取的字段（`source.display_bbox`、`occurrences[]`、`source.handle`、`source.bbox`）不变。事实要画框，信封须带上面三项（`record_type` `GroundFact`、`origin` `deterministic`、`producer` 为已批准的写入方），且引用最新修订或位置与最新修订相同。

### 10.2 事实上的 `display_bbox` 与 `occurrences`

Ground 图纸事实的载荷（`value.payload`，否则 `value.candidate`，否则 `value`）可带：

- `source.display_bbox`：在事实**本图**上要圈出的框（DWG 世界坐标 `[x0, y0, x1, y1]`）。本图取 `scope.drawing_ref`（去掉 `drawing:` 前缀），没有时取 `source.drawing_number`。用于圈住构件本身，而不是 `source.handle` 那条文字（如板区格、整块筏板）。
- `occurrences[]`：构件在各图上的出现，每项 `{drawing_id（也接受 drawing_ref）, display_bbox?, bbox?, outline_handles?, handles?}`；`leader` 等其他字段不参与画框。

一个 fact_ref 在证据项的图 D 上按顺序取第一个可用的结果：

1. D 既不是本图、也没有 D 的 occurrence：略去，原因 `fact_not_on_drawing`，附 `drawings`（本图在前，再按 occurrences 顺序）。不属于任何图的事实也按此处理，`drawings` 为空。
2. 声明的框：`source.display_bbox`（仅 D 为本图时）→ D 的 occurrence 的 `display_bbox` → 其 `bbox`。按 10.5 校验、裁剪、判断大小；不能用时继续下一步。
3. D 的 occurrence 的 `outline_handles` 与 `handles`：逐个取 presenter view 中的框，相邻的合并成簇（10.5），每簇一个框。
4. 原有规则，仅 D 为本图时：`source.handle` 的框（该 handle 记入证据 `handles`）；`schedule_row` 再取它写明的 handle（同 10.1 点选命中事实，按 10.5 成簇）；否则 `source.bbox`（按 10.5 处理）。仍取不到时略去，原因按 `box_too_large`、`handle_ambiguous_on_drawing`、`no_box_on_drawing` 的顺序取最先出现的一个。

不带 `display_bbox` / `occurrences` 的事实，结果与以前相同（handles、fact_refs、boxes 及顺序），只多了 10.4、10.5 的拒绝规则。同一证据项内重复的 fact_ref 只算一次；与已有框相同的框不重复画。

写入方约定（供抽取器参照，本工具不强制）：

- `slab_panel` 的 `source.handle` 是 `h=` 文字；要圈出整个区格，写 `source.display_bbox = geometry.bbox`，否则框住的是 `h=` 文字。
- `slab_instance` 的 `source.display_bbox` 写本图上的轮廓外包；各图的出现写进 `occurrences`（`bbox` 和/或 `outline_handles`）。
- `column_instance` 的 `source.handle` 就是轮廓 handle，不需要 `display_bbox`。

### 10.3 `object_refs` 与构件名

证据项可选字段 `object_refs`：Ledger 对象的 stable_key 列表（上限见 10.6）。

解析链：对象 → 当前修订的 `geometry_binding_refs` → Ledger 中 `subject_ref` 为该对象的 `GeometryBinding` 的 `geometry_fact_refs` → Ground 几何事实。之后：

- 事实在某张图上（本图或 occurrences）：按 10.2 在 D 上取框。
- 图面几何（`cad_geometry_profile`，它的 `bbox` 是建筑局部毫米坐标，从不画）：按 10.4 只用 CAD handle。

一个对象的所有框算一组（10.5 的上限按组轮流）。画出框的对象写进证据的 `object_refs`，其几何 fact_ref 写进 `fact_refs`，两者都保存在问题库记录里。误写进 `object_refs` 的 Ground fact_ref（`ground.<kind>:<hash>@N` 形）按 fact_refs 解析，并警告一次。

`ui.selection.resolve` 的命中按来源写：

| 命中来源 | 写法 | 结果 |
|---|---|---|
| `ledger` | `object_refs` 写 `stable_key` | 按上面的解析链画框 |
| `ground_fact` | `fact_refs` 写 `preview.fact_ref`（带 `@修订号`） | 轴线、标注、平法标注、索引符号按自身 handle 画框，柱表行按 10.2；`axis_grid` 整套轴网为 `fact_kind_not_boxed`，改引用具体轴线的命中 |
| `compiler_preview` | `handles` 写命中的 `handle`，`drawing_id` 写它所在的图 | 按 handle 画框（尚未入账，没有可引用的 ref） |

`components[{ref, label}]`：每个画出框的 fact_ref / object_ref 一条，保存在问题库记录里。`label` 由服务端从事实本身生成：类别名加编号，如 `柱 KZ-1`、`筏板 BPB01`、`柱表 KZ-1`、`门窗表 M1`、`轴线 1`、`标注 C8@180`、`平法标注 φ8@200`、`索引符号 3`；没有编号的说明类事实用属性名，如 `图纸说明 抗渗等级`；都没有时只有类别名，如 `板区格`；对象取其几何事实的 `compiler_object_type`，如 `梁`。编号只取标量文本，空白合并，超过 16 字截断加 `…`；保存时整个 label 至多 40 字。从不取模型写的文本。`review.findings.list` 卡片和问题标签弹窗把同名构件合并计数，如 `梁段 ×12`。

一次调用内的查找会缓存：所有证据项的 fact_ref 一次取出（最新修订也一次查完），对象的当前修订按 Ledger 版本缓存，handle 所在图的对照表按各图 `index.json` 的修改时间缓存。

接线：`build_full_catalog` 把 `view_service` 经 `findings_executors(..., view_service=...)` 交给记录工具，`ToolRuntime.execute` 和桥接调用都能解析 object_ref（有测试）。没有传入时，每个 object_ref 都以 `ledger_unavailable` 略去。

### 10.4 跨图与块内 handle

- 图纸目录（`drawing_catalog`）里各图 presenter view 的 `index.json` 的 `by_handle` 给出每个 handle 所在的图；不在目录里的目录不读。出现在几张图上的 handle（实时项目 9 个）在定位图面几何时不用。
- 图面几何（直接引用或经对象）：其余 handle 按所在图计数，数量最多的图是它的所在图（并列时都算）。D 不是所在图时略去，原因 `fact_not_on_drawing`（对象为 `object_not_on_drawing`），`drawings` 是所在图；D 是所在图时只画仅在 D 上的那些 handle（按 10.5 成簇）。
- 同一 handle 在 D 上有多个不同的 `occurrence_id`（块参照里的图元，实时项目 20 个）：位置不唯一，不在任何一处画框，原因 `handle_ambiguous_on_drawing`。直接引用的 handle、occurrence 的 handle、`source.handle` 都这样处理；`source.handle` 不能用时仍可退到 `source.bbox`。
- `cad-entity:<drawing>:<handle>` 形式的引用指向别的图时略去，原因 `handle_not_on_drawing`，`drawings` 是那张图。

### 10.5 框的校验与上限

- 图框：该图 `index.json` 的 `frame_bbox`，没有时取 `view_bbox`，再没有时取该图全部图元的外包。handle 的框和事实声明的框都按同一个图框裁剪、判断大小。
- 校验：坐标须是有限数；与图框求交，部分越界的裁剪到图框。完全在图框外，或有面积的框只碰到图框边线（交出零面积）时不画。图框内的线段和点照画。
- 过大：裁剪后的框面积超过图框面积的 50% 时不画，原因 `box_too_large`。依据实时项目数据：718 个旧候选事实里，最大的框占图框 37.67%（按 handle 取的框最大 0.17%），这条规则不改变任何一个；presenter view 里超过 50% 的单个图元有 757 个，都是图框、标题栏这类整图尺度的线，25%–50% 之间只有 15 个。
- 成簇：多个 handle 的框，间距不超过图框短边 1% 的传递合并为一个框；合并后过大的簇不画。以前的整体并集在实时项目的 660 个梁对象里有 28 个超过图框一半；按 1% 成簇后最大的簇占图框 1.43%，一根梁最多 33 个框。
- 上限：每项证据最多画 36 个框（`MAX_BOXES_PER_EVIDENCE`）。先画直接引用的 handle 和事实 `source.handle` 的框，再按组（一个 fact_ref 或一个 object_ref 一组）轮流各取一个框，直到 36 个。三个列表各至多 12 个引用，所以每个画出框的引用至少有一个框；超出的框不画，警告写明哪项证据少画几个（`findings[i].evidence[j] 少画 N 个`）。

### 10.6 列表上限与略去原因

- 输入：每项证据的三个列表去重后各解析前 12 个，多出的给一条汇总警告，并逐条列进该项的未解析引用，原因 `ref_over_list_cap`（计入 `unresolved_count`，按下面的回显上限列出）；单个引用超过 200 字符的略去，原因 `ref_too_long`（回显时只显示前 60 个字符加 `…`）。
- 回显：`recorded[]` / `rejected[]` 每条的 `unresolved_refs` 至多 20 条、整次调用合计至多 40 条，`unresolved_handles` 是已列出的这些引用去重后的列表，`unresolved_count` 是该条的总数；`resolved_handles`、`resolved_object_refs` 每条至多 20 个、整次合计至多 40 个。被截断时该条加 `unlisted`（如 `unresolved_refs 另有 3 条未列出。`），汇总警告也写明列出和未列出的条数。被拒的问题先用整次的配额。最坏情况（20 条问题 × 6 项证据 × 3 个列表 × 12 个 200 字符的坏引用）的结果也在 48 000 字节的内联预算内（有测试）。
- 桥接对本工具不因 fact_ref 不在 Ground 而整次失败（`tool_invoke.PER_REF_FACT_CHECK_CAPABILITIES`），由本工具逐条给 `fact_not_found`。对本工具，桥接先去掉参数里 fact_ref 形字符串的首尾空白再查找和调用，所以 `"…@1 "` 与 `"…@1"` 结果相同，问题库里存去空白后的写法；其他工具不变。

每条未解析引用为 `{ref, drawing_id, reason, drawings?, current_ref?}`；警告按原因汇总条数（用下表的中文标签）。

| reason | 中文标签（警告里显示） | 说明 |
|---|---|---|
| `unknown_drawing` | 图纸不存在 | drawing_id 不是已知图纸，整项丢弃 |
| `handle_not_on_drawing` | handle 不在该图上 | `cad-entity:` 引用指向别的图时 `drawings` 是那张图 |
| `handle_ambiguous_on_drawing` | handle 在该图上有多处（块内图元），位置不唯一 | |
| `box_too_large` | 框超过图框面积一半，不能指认位置 | |
| `fact_not_found` | Ground 中没有该事实 | |
| `fact_ref_without_revision` | fact_ref 缺少 @修订号（应抄 preview.fact_ref） | |
| `fact_not_drawing_evidence` | 不是已批准的图纸提取工具写的事实（如方案、资料、推断或审查记录），不能画框 | 信封三项缺失或不符，见 10.1 |
| `fact_kind_not_boxed` | 这类图纸事实不画框（如整套轴网），请改引用具体轴线、构件或它们的 handle | 只略去这一条 |
| `fact_withdrawn` | 事实已撤回 | 被引用的修订或最新修订已撤回 |
| `fact_superseded` | 事实已有新修订，位置变了或已不能画框，请核对后改引用 current_ref | 带 `current_ref` |
| `fact_not_on_drawing` | 事实不在该图上 | `drawings` 是它所在的图 |
| `no_box_on_drawing` | 在该图上没有可画的框 | 框全在图框外，或 handle 解析不到 |
| `ledger_unavailable` | Ledger 对象视图不可用 | 未接入对象视图，或读取 Ledger 失败 |
| `object_not_found` | Ledger 中没有该对象 | 没有当前修订 |
| `object_without_geometry` | 对象没有几何事实 | 没有几何绑定，或绑定的几何事实不在 Ground |
| `object_not_on_drawing` | 对象不在该图上 | 能确定时 `drawings` 是它所在的图 |
| `geometry_not_sheet_coordinates` | 对象几何不在图面坐标且没有 CAD handle，不画框 | |
| `ref_too_long` | 引用超过 200 字符 | |
| `ref_over_list_cap` | 超出该列表的解析个数上限，未解析 | 每个列表第 12 个以后的引用 |

被拒问题的 `reason` 另有 `quote_not_found`（方案原文未找到）、`evidence_unresolved`（图纸证据无法定位，`plan_internal` 除外）和 `duplicate_in_call`（与本次调用中的另一条重复：标题、方案原文相同，证据也落在同一批图纸位置）。聊天卡片显示这些中文标签，`ui.reveal_findings` 的跳过原因 `not_found`、`withdrawn`、`no_evidence_on_drawing` 分别显示为“问题库中没有这条问题”“问题已撤回”“这张图上没有它的证据”；记录结果每条显示 `unresolved_count`（“N 个引用未定位”）。
