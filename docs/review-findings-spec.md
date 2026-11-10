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

用途（purpose 建议文本）：记录模型审查方案得出的问题，每条必须带方案原文引用和图纸证据（图号 + CAD handle）；只写审查问题库，不写 Ground。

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

约束：`findings` 0–20 条，`withdraw_finding_ids` 0–20 条，二者至少一项非空；`title` ≤ 60 字，`label` ≤ 16 字（缺省时由 title 截取），`reason` ≤ 400 字，`suggestion` ≤ 200 字，`quote` ≤ 200 字，`note` ≤ 120 字，每条 `evidence` 1–6 项，每项 `handles` ≤ 12。这些上限要同时写进 purpose/L2 提示（DSH 会剥掉 schema 里的长度约束）。

服务端校验：
- `inbox_entry_id` 必须存在，否则 `not_found`。
- `quote`：去空白后必须是方案正文某段的子串（有 `paragraph_id` 时先查该段）；找不到则该条拒绝，原因 `quote_not_found`。
- `evidence[].drawing_id` 必须是已知图纸；`handles` 逐个在 presenter view 中解析出 bbox；`fact_refs` 由 Ground 候选的 `source.bbox`/`handle` 解析。一条证据一个框都解析不出来则该证据丢弃；整条问题没有任何可解析证据时拒绝，原因 `evidence_unresolved`（`plan_internal` 类别允许没有图纸证据）。
- 去重：`finding_id = "rf-" + sha256(project|inbox_entry_id|title|排序后的 drawing:handle 列表|quote)[:12]`，已存在则视为更新（revision+1）。
- `withdraw_finding_ids`：写入新 revision，`status = "withdrawn"`。

输出 `data`：`recorded`（每条含 `finding_id`、`title`、`severity`、`drawing_ids`、`resolved_handles`、`unresolved_handles`）、`rejected`（`index`、`reason`）、`withdrawn`、`open_count`。

### 2.2 `review.findings.list`

输入：`{inbox_entry_id?, drawing_id?, severities?: [..], status?: "open"|"withdrawn"|"all"（默认 open）, limit?: 1–50（默认 20）}`。

输出 `data.findings`：卡片 `{finding_id, title, label, severity, category, reason, suggestion, plan_anchor{section, quote}, evidence:[{drawing_id, drawing_title, handles, note}], recorded_at, status}`，不含坐标；另给 `counts`（按严重度、按图纸）。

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
  返回 `{"project_id", "drawing_id", "findings":[…]}`；每条为第 3 节 `items` 的字段，加 `inbox_entry_id`、`recorded_at`、`status`、`evidence:[{drawing_id, drawing_title, handles, note, boxes}]`。带 `drawing_id` 时 `boxes` 只含该图的框；不带时返回全部问题，前端按 `evidence[].drawing_id` 分组。
- `GET /api/v1/projects/<p>/documents`：与 `ui.catalog.documents` 的 `data` 相同。
- `GET /api/v1/capabilities` 不带 `project_id` 时返回与导出清单相同的权威注册表行（不再 400），供 DSH 启动时拉实时清单。
- 上传沿用现有 `POST /api/v1/projects/<p>/inbox`（multipart 字段 `file`）。

## 6. 存储

- 路径：`.runtime/desktop-projects/<p>/review/findings.jsonl`（`ProjectLayout.review_findings`，`ensure_space` 建目录）。
- 追加写，按 `finding_id` 取最新 revision；文件锁（桥接是多线程）。
- 记录字段：`schema_version "1.0.0"`、`record_type "ReviewFinding"`、`finding_id`、`revision`、`status`、`origin "llm"`、`provenance`（`model_review` 或 `imported`）、`project_ref`、`session_ref`、`recorded_at`、`inbox_entry_id`、`plan_title`、`severity`、`category`、`title`、`label`、`reason`、`suggestion`、`plan_anchor{paragraph_id, section, quote}`、`evidence[{drawing_id, drawing_title, handles, fact_refs, note, boxes}]`、`source_finding_id`。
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
