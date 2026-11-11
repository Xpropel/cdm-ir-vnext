# 柱、板提取工具设计（`extract.column_extractor` / `extract.slab_extractor`）

版本：v1 设计稿，2026-11-10。范围：只做规划，不含代码改动。

依据：
- 对真实图纸数据的只读实验（`outputs/official-structure/presenter-view/sheets/<图号>/entities.jsonl` 等），脚本放在 `/tmp/cs_exp/`，不进仓库。
- 侦察报告 `.runtime/recon/column_slab_report.md`（与本文实验互相印证，个别数字以本文实验为准并注明）。
- 现有代码阅读（文件见各节）。

写作时 `docs/llm-assisted-tools-architecture.md` 尚不存在，所以第 5.4 节单列“对共享 LLM 辅助接口的假设与需求”。该文档出来后，以它为准对齐。

**实施决定（2026-11-10，按各项推荐方案暂定，负责人可以改）。与正文不一致时以这里为准：**

- **辅助接法采用“分两步”**，细则见 `docs/llm-assisted-tools-architecture.md` 6.4。两个提取器是确定性的 Ground 写入者，自己不调模型。正文相应作废三处：6.2、6.3 的入参 `assist` 去掉；输出里的 `assist` 块改为只读叠加的形状（架构文档 3.9）；WP-D 的执行器不接收辅助运行器，只接收叠加读取器。A1、A2 作为任务注册到共享层，由 `assist.resolve` 执行。
- **待决问题 1**：同意把板的身份规则改为“有编号，或图纸说明给出默认板厚与标高”；无号板称“板区格”，并标明取自图纸默认值。
- **待决问题 3**：比例在新工具和二维点选容差里按证据修正（WP-G）；现有梁对象、视图变换和三维的修正放到 P2、P3。
- **待决问题 6**：辅助提议放 Workspace 的独立流，不放 Ground；界面显示辅助值并标注“模型辅助，待确认”。
- **待决问题 7**：约 1000 条 `slab_panel` 全部写入 Ground。
- **待决问题 11**：标高名称归并只做一套（A1），三处共用。
- 其余待决问题（2、5、8、10）按正文建议执行；4、9 属于 P3，到时再定。
- **2026-11-10 补充（跨图补全、全项目骨架、模型设定）**：`docs/cross-sheet-completion-design.md` 已被采纳为基础（其中第 10.1 节的决定同为暂定）。它改了本文下列条目，正文各处已加"2026-11-10 更新"的注；不一致时以这里和该文档为准。
  - **3.1、3.2**：确定性事实层增加 `cross_sheet_value`（代码从同一套图的别的图上得出的取值，范围已由代码核对）；`provenance` 增加 `cross_sheet`，属性形状增加 `source_drawing_id`。
  - **3.3、3.4**：现有事实的字段不动。两类覆盖事实增加 `gaps[]`；`uncovered` 字符串保留到下游改完再删。
  - **5.1（A1）**：候选选项来自全项目骨架的标高表；输出同时写成"名称未解"类缺口的处理结果；加一道平面核对。
  - **6.2、6.3**：输出增加 `gaps[]` 和跨图取值（柱、板的 `concrete_grade`；带号板另有 `impermeability`、`cushion`）。
  - **板读图器在比例未证实时的行为**：视图的比例没有证实（`unit_unresolved`）时，板读图器只返回图级的 `slab_field`，不出区格，原因写 `unit_unresolved`。正文 3.2 和 6.3 原来的写法是保留区格、毫米字段为空，作废。柱工具不变。
  - **7.4**：跨图找到的不同说法同样全部保留，不设"图面说明优先于总说明"的规则。
  - **8.3**：跨图证据一张图一个证据项，框画在原文所在的图上。
  - **8.5、WP-K**：三维的平面位置和标高证据改为从全项目骨架取（该文档第 11、12 节，工作包 K5、K6）。
  - **模型设定（业主 2026-11-10 定）**：目标配置是 DeepSeek V4.1 Flash、思考 MAX、输出上限 128K、上下文 1M，智能体会话和工具内部调用（A1、A2）都用这一套（**业主 2026-11-11 确认**）：A1、A2 声明 `max`，每次请求显式传入（架构文档 3.15）。思考 MAX 单次调用实测中位 115 秒，所以 A1、A2 在后台任务里运行，提取器只读已存的提案；11.1 风险 10 说的"30 s 内同步完成"不再适用。风险记录：三次实测里封闭选择和条款拆分在关闭思考时更准，靠逐字校验、封闭选项和平面核对兜底，用金样持续监测。

项目原则在本设计中的落点：
- 图纸事实、方案主张、模型结论、人工决定分开存。
- DWG 只读。
- 每个结论能追到图号、图名、CAD handle。
- 方案里的数值不回填图纸事实。

---

## 1. 现状

### 1.1 五个相关能力今天的真实状态

| 能力 | 状态 | 今天调用会得到什么 |
|---|---|---|
| `extract.column_extractor` | 占位（`_EXTRACT_STUBS` → `not_enabled_executor`，enabled=False） | `not_enabled`，附固定提示“柱轮廓尚未点亮…不要重试本 stub”。不写 Ground。 |
| `extract.slab_extractor` | 占位，同上 | `not_enabled`。不写 Ground。 |
| `extract.structure_schedule_row_extractor` | 占位，同上 | `not_enabled`。 |
| `extract.column_schedule_table` | 真实执行器（`p1_extractors.py`），可写 `schedule_row` 事实 | 本项目返回 0 行。原因见 1.2。 |
| `extract.structure_specialist_ground` | 真实执行器，不接受任何参数 | 发布 718 条 `structure_extraction_candidate` 和 8 条覆盖事实。其中柱、板相关的只有说明类文字规则（如混凝土等级），没有构件实例。 |

柱、板两个能力的 ID 已在 `CONSTITUTION_CAPABILITY_IDS` 里，模型看得见，但都不在 `APPROVED_GROUND_WRITERS` 里。

### 1.2 为什么现有代码在这套图上一个柱、一块板都认不出来

| 环节 | 现象 | 原因 |
|---|---|---|
| 编译器柱提取（`extractors/column.py`） | `components/column_extractor` 0 条 | 尺寸阈值 150–2500 直接和图面单位比较。本图 1 单位 = 100 mm，柱轮廓只有 3.5–9 个单位，全部被当成“太小”。另外 `COLUMN_MARK_RE` 不接受带连字符的 `KZ-1`。 |
| 编译器板提取（`extractors/slab.py`） | `components/slab_extractor` 0 条 | 规则写明“没有编号就不是板”。本项目楼层板平面没有任何板号，板厚和标高写在每张图的说明里。 |
| 柱表工具（`schedule_row.harvest_column_schedule`） | 在 `/tmp` 副本上实测：`status=missing`，0 行 | 它只认“柱名 / 标高 / b×h”表头的行列式柱表。本项目是截面大样式柱表（每格一个截面大样加四行文字）。`table_extractor` 在 12/33 上只找到 1 张表（73 格，全是尺寸数字），13/33 和 11/33 上是 0 张。 |
| 候选与建筑模型 | `candidate_groups.jsonl` 只有 330 条梁；`building_objects.jsonl` 727 条全是梁（BeamDesignSegment 330、BeamInstance 330、BeamType 67） | 上游没有候选。 |
| 竖向体系 | `storey_height` 为空；`level_elevation` 18 个标高全部 `unresolved_no_llm_proposal` | 全套图没有楼层表。`LADDER_SEGMENT_RE` 只认“~”，不认本项目图名里的“至 / 标高 / m”。 |

### 1.3 下游其实已经搭好了架子

这些代码已存在，只是没有输入：
- `model/builder.py`：能生成 ColumnType、ColumnDesignSegment、ColumnRun、SlabType、SlabInstance。
- `vnext/building_model_import.py`：`_TYPE_MAP` 已映射柱、板；编译产物变化后 `maybe_import_building_model()` 自动导入 Ledger。
- `validation/policies.py`：有 column、slab 策略，但字段只有 mark、width_mm、depth_mm，没有标高和板厚。
- `vnext/selection_resolve.py`：有 Ledger 命中、柱的轴网交点吸附、柱号带出 `schedule_row` 的逻辑。
- `disciplines/structure/shower3d/{column,slab}.py`：3D 适配器已注册。
- `cdm_ir/llm/*`：有 `LLMTaskRunner`、缓存、防伪校验器（数值逐字、文本子串、枚举、候选封闭）。它面向编译期的命令行后端，不是运行时智能体用的模型通道。

结论：缺的是“前端识别”。本设计的核心是补上一套读图库，同时供运行时工具和（第二阶段）编译器候选使用。

### 1.4 测试现状

`tests/` 只有 6 个文件（bridge_runtime、ground_append_index、page_limits、plan_sections、review_findings、smoke），没有任何柱、板、柱表相关测试。

---

## 2. 图纸证据与实验结果

图纸目录（正式图号 → 内部图号 → 图名）中与本设计有关的：

| 图号 | 内部号 | 图名 |
|---|---|---|
| 05/33 | 6DC25 | 基础平面图 |
| 06/33 | 6D8D4 | 水池处筏板基础底板配筋图 |
| 07/33 | 6D583 | 地下水池墙柱平面定位及配筋图 |
| 08/33 | 57C41 | 基础顶面至标高7.750m柱平面定位图 |
| 09/33 | 57F92 | 标高7.750m至标高15.250m柱平面定位图 |
| 10/33 | 582E3 | 标高15.250m至主屋面（标高22.50m）柱平面定位图 |
| 11/33 | 58634 | 主屋面至楼电梯屋面柱平面定位图、框架柱配筋表3 |
| 12/33 | 38616 | 框架柱配筋表1 |
| 13/33 | 58E20 | 框架柱配筋表2 |
| 14/33 | 42685 | 标高-0.050m处现浇板配筋图 |
| 16/33 | 170A6 | 标高4.150m处现浇板配筋图 |
| 19/33 | 239FD | 标高7.750m处现浇板配筋图 |
| 21/33 | 23D5E | 标高11.500m处现浇板配筋图 |
| 23/33 | 240BF | 标高15.250m处现浇板配筋图 |
| 25/33 | 24420 | 标高18.850m处现浇板配筋图 |
| 27/33 | 24781 | 主屋面现浇板配筋图 |
| 29/33 | 25A49 | 楼梯、电梯机房屋面梁板配筋图 |
| 30/33 | 25D9A | 9-10轴楼梯、电梯机房屋面梁板配筋图等 |
| 33/33 | 6D11D | 厂廊梁板柱结构图 |

### 2.1 比例：1 图面单位 = 100 mm

- 图框是 1189×841 个单位（A0 纸的毫米数），平面按 1:100 画在纸面坐标里。
- 相邻轴线尺寸校验（12 张平面）：尺寸文字 ÷ 轴线间距，184 次得到 100。例：`170CB` “87340” 对应 873.4 单位；`6ED67` “8320” 对应 83.2 单位；`81362` “10100” 对应 101.0 单位。08/33、09/33、10/33 各 22/22，05/33 为 28/28，06/33 为 12/12。
- 另有 33 次得到 50、25、20。这些是次梁分格尺寸被错配到整开间，说明校验必须用“尺寸线两端都落在轴线上”，不能只看文字位置。
- 柱表里的截面大样是 1:25：210 个大样的“b×h 文字 ÷ 大样外框”全部等于 25.0。
- 现有数据把比例记成未知：`view_transforms.jsonl` 里 `scale: 1.0`、`unit_status: "unresolved"`。`builder._candidate_unit_scale` 对坐标值大于 100 的一律按 mm 处理，所以现有梁对象的坐标实际小了 100 倍。

### 2.2 柱平面

各图清点：

| 图 | 闭合柱轮廓（COLU 层） | 柱号文字 | 备注 |
|---|---|---|---|
| 08/33 (57C41) | 66 | 66（KZ-1…KZ-35，共 35 种） | |
| 09/33 (57F92) | 66 | 66 | |
| 10/33 (582E3) | 65 条多段线 + 1 个由 4 条 LINE 围成的柱 | 66 | |
| 11/33 (58634) | 平面 46 个（36 个 KZ、10 个 LZ-36），另有 18 个柱表大样 | 64 + 表头 4 | 一张图上两个局部平面加一张柱表 |
| 33/33 (6D11D) | 48 | 18（KZ-1…3，各带引线） | 一张图 8 个子图，其中 3 个柱平面 |
| 07/33 (6D583) | 18 | 45 个 YBZ（墙边缘构件） | 不属于框架柱 |
| 各层板图、梁图 | 各 66（屋面 95–99） | 无 | 只是底图，柱工具不从这些图取实例 |

柱号与轮廓的绑定：
- 08/33、09/33：66/66 一一对应，间距全部是 1.01 单位，无歧义。
- 10/33：64 个直接对应。`4CD14`（KZ-18）旁边的柱由 4 条 LINE（`4C9DB`–`4C9DE`）围成，外包 7.0×6.0 单位，即 700×600 mm。只找闭合多段线会漏掉它，并让同轴上 9.4 m 外的另一根柱 `4C9E3` 得到两个柱号（它自己的 `4CD48` 和这个 `4CD14`）。把首尾相接的 LINE 闭合成环即可解决。
- 33/33：柱号离轮廓 18.1 单位，靠 18 条引线连接；48 个轮廓里 30 个没有柱号。
- 全部轮廓都是矩形（8、10、12 个顶点的多段线面积等于外包矩形）。

轴网定位：
- 54 个柱在轴线交点 200 mm 以内。
- 12 个柱沿轴线偏出 3.2–3.5 m（例：`4B497` KZ-2 在 1 轴上、距 A 轴 3500 mm）。所以位置必须记成“轴号 + 偏移”。
- 全局合并轴网里有两根 “B” 轴，按图取各自的轴线更可靠。

跨图一致性（08–11/33 四张图合计 243 个多段线轮廓）：
- 共 81 个平面位置；没有任何位置在不同标高段的图上换柱号。
- 出现在 3 张图上的位置 43 个，4 张图 20 个，1 张图 13 个，2 张图 5 个。

### 2.3 柱表（截面大样式）

版式：表格每一列是一个柱号，自下而上每格是一个标高段。每格包含截面大样外框（COLU-DE 层）、引线、四行文字（柱号 / b×h / 纵筋 / 箍筋）、侧边筋标注（COLU-YW 层），以及格子下方“标高”子行里的范围文字。

结果：
- 共 211 格（12/33 有 98 格，13/33 有 95 格，11/33 有 18 格），规则直接解析出 210 格，共 36 个柱号（KZ-1…KZ-36）。
- 已解析的 210 行里，同一柱号各段的数字端点全部首尾相接，没有缺口。
- 平面与柱表交叉校验：243 个平面柱中 233 个的“轮廓尺寸 ×100”等于同柱号、同标高段的柱表截面。其余 10 个是 LZ-36（见下）。

KZ-1 的四行（`%%139` 是钢筋符号的 CAD 转义）：

| 标高段原文（handle） | 大样 | 柱号文字 | 截面 | 纵筋 | 箍筋 |
|---|---|---|---|---|---|
| 基础顶面 - (-0.050)（`5AE17`） | `4DDBC` | `4DDBE` | 700x700（`4DDC2`） | 16Φ25（`4DDC6`） | φ10@100（`4DDCA`） |
| (-0.050) - 7.750（`58AEB`） | `4DE05` | `4DE07` | 700x700 | 16Φ22 | φ10@100/200 |
| 7.750 - 22.450（`5AE19`） | `4DE46` | `4DE48` | 700x700 | 16Φ20 | φ10@100 |
| 22.450-楼梯屋面（`58AED`） | `4DE87` | `4DE89` | 500x500 | 12Φ18 | φ10@100/200 |

实测到的规则失效点：

| 编号 | 现象 | 证据 | 处理 |
|---|---|---|---|
| F1 | 一格的标高文字不在说明层而在表格文字层，且用 “~” | 13/33 上 KZ-24 顶格（大样 `505BB`，500x500），范围文字 `505F2` “30.400~33.700” | 找范围文字时不限图层，接受 “-”“~”“至” |
| F2 | 同一根柱两种叫法 | 11/33 表头和平面写 LZ-36（10 个实例，350×350，例：轮廓 `4D4FE`、柱号 `4D7FB`），大样内文字写 KZ-36（大样 `5A9F0`，350x350，8Φ20，φ8@100） | 报 `mark_alias_conflict`，交人确认，不自动合并 |
| F3 | 表格线画法不统一 | 12/33 的格子是闭合多段线；13/33 是 35 条多段线加 417 条散 LINE | 用线段重建网格，不依赖闭合格 |
| F4 | 标高段端点是名称不是数字 | 210 行里 35 行下端是“基础顶面”，21 行上端是“楼梯屋面”；另 15 行写“主屋面（22.500）”，自带数字 | 自带数字的直接用；纯名称的保留名称，数值留空（见 5.1） |

“楼梯屋面”的数值随位置不同：29/33 说明 `3B62C` “1-2轴楼梯电梯屋面为建筑找坡标高26.200”，30/33 说明 `3BD71` “9-10轴楼梯电梯屋面为建筑找坡标高31.600”。另外，KZ-24 在“22.450-楼梯屋面”一段（大样 `50585`）之上还有一段“30.400~33.700”（F1 那一格），这个 30.400 与上面两个数字的关系图上没有文字说明。所以名称标高不能靠推算填数。同一层在图上有四种写法：“楼梯屋面”（柱表）、“楼电梯屋面”（11/33 图名 `58AB5`）、“楼梯、电梯机房屋面”（29/33 图名 `3B62A`）、“楼梯电梯屋面”（说明）。“主屋面”也有 22.450（柱表段）、22.50（10/33 图名 `58AB2`）、22.500（柱表）、22.500-23.000（27/33 说明 `24862`）几种数字。

图名解析：9 个柱平面图名里 7 个能用“标高X至标高Y”的规则解析；11/33 第二个局部平面的图名被拆成两段文字（`58AD4` 加 `58ABB`），07/33 的图名带“处地下水池墙柱”后缀。

### 2.4 楼层板

事实一：楼层板平面没有板号。板厚和板面标高来自每张图的说明第 1 条。

| 图 | 说明（handle） | 板面标高 (m) | 默认板厚 (mm) | 例外 |
|---|---|---|---|---|
| 14/33 | `447CE` | -0.050 | 250 | 无 |
| 16/33 | `236AE` | 4.150 | 120 | 大厅处一个 `h=0`（`577`） |
| 19/33 | `247C1` | 7.750 | 140 | “卫生间:7.700”；7 处 `h=120` |
| 21/33 | `247EB` | 11.500 | 120 | 无 |
| 23/33 | `24815` | 15.250 | 120 | “卫生间:15.200” |
| 25/33 | `2483F` | 18.850 | 120 | 无 |
| 27/33 | `24862`、`24866` | 22.500–23.000（结构找坡） | 120 | 6 处 `h=140`；“电梯机房,排烟机房板面标高22.450” |
| 29/33 | `3B62E`、`3B62C`、`3BD3C` | 1-2 轴 26.200（建筑找坡）；9-10 轴楼面 28.250 | 120 | 4 处 `h=140`、2 处 `h=120` |
| 30/33 | `3BD73`、`3BD71` | 9-10 轴 31.600（建筑找坡） | 120 | 2 处 `h=120` |
| 33/33 | `66F2F`、`66F3A` | 7.650、15.150（两个子图） | 120 | 无 |

规则覆盖情况：
- 默认板厚：“（未特殊注明的）现浇板厚均为N”，11 条说明全部命中。
- 默认标高：“现浇板面结构标高X”或“结构标高:X”，6 条直接命中。
- 带范围的例外条款共 6 条（卫生间 2 条、电梯机房/排烟机房 1 条、1-2 轴 1 条、9-10 轴 2 条），加上屋面找坡的标高区间 1 条，句式各不相同。
- “卫生间”在 19/33、23/33 的结构图上没有对应的房间文字，仅凭结构图无法确定是哪几块板。

事实二：板的边界可以由梁线确定地切出来。做法是把 BEAM、BEAM-DASH、WALL、COLU 层的线段网格化，求连通区域（下称“板区格”）。7 张主楼层板图的结果：

| 图 | 板区格总数 | 判为板 | 判为洞口/无板 | 无线索 |
|---|---|---|---|---|
| 14/33（-0.050） | 80 | 40（1170 m²） | 40（3355 m²） | 0 |
| 16/33（4.150） | 24 | 15（319 m²） | 9（4463 m²，含 4277 m² 的通高大厅） | 0 |
| 19/33（7.750） | 281 | 272（3902 m²） | 8（184 m²） | 1 |
| 21/33（11.500） | 24 | 15（319 m²） | 9 | 0 |
| 23/33（15.250） | 281 | 272（3916 m²） | 8 | 1 |
| 25/33（18.850） | 26 | 17（315 m²） | 9 | 0 |
| 27/33（主屋面） | 276 | 269（3979 m²） | 6 | 1 |
| 合计 | 992 | 900 | 89 | 3 |

判别线索：
- 无板：HOLE 层的折断线符号覆盖整个区格、STAIR 层的交叉线、文字“楼梯N / 电梯井”、`h=0`。
- 有板：板底筋穿过、`h=N` 文字、板面筋穿过。
- 3 个无线索的区格是同一位置的 0.9×3.1 m 小格（19/33 上外包为 `[40803.2, 145262.0, 40812.6, 145292.5]`）。
- 把叠加图与底图对照抽查（16/33 全图和东侧放大、14/33 全图、19/33 全图和西北角放大），未发现判错。尚未做逐格人工核对，验收时需要补（见第 9 节）。

事实三：`h=N` 的归属。14 处 `h=` 文字中 13 处落在唯一的板区格内（例：19/33 的 `6B9D` 落在 `[41628.2, 144921.0, 41645.7, 144944.5]`）。1 处（`38E0F`）落在被原型的面积下限过滤掉的窄格里，正式实现不能设这个下限。

事实四：配筋文字与钢筋线。
- 稀疏图上按最近距离全部唯一：16/33 为 28/28 和 16/16，14/33 为 13/13 和 13/13，文字到钢筋线的垂距稳定在 2.3 单位。
- 密集图上“最近距离”不够：19/33 的 247 条文字里 53 条（21%）最近和次近相差不到 1 单位；27/33 是 489 条里 11 条（2.2%）。需要加上“文字方向与钢筋平行、文字投影落在钢筋线范围内”的条件。

未测部分：29/33、30/33、33/33 是多子图图纸。现有轴线结果把几个子图的轴线混在一起（29/33 的数字轴出现两组 1、2、9、10），33/33 的轴线状态是 partial、0 根。这三张图的板区格要等子图切分做完才能算。16/33 外侧的雨篷 YP1–YP3（悬挑板）不在梁围合区内，原型没有覆盖。

### 2.5 筏板 BPB01（05/33、06/33）

| 内容 | 05/33 (6DC25) | 06/33 (6D8D4) |
|---|---|---|
| 板号与板厚 | MTEXT `6EE95` “BPB01 h=600”（BASE-FB-JZ 层），外包 `[43551.7, 149527.4, 43573.4, 149530.4]` | 说明 `6B8DC` “筏板混凝土等级C35,厚度为600mm” |
| 引线 | `6EE94`，下端点 (43550.7, 149505.2) 落在轮廓内 | 无 |
| 轮廓 | BASE-FB 层 4 条 LINE `80B46`–`80B49`，矩形 `[43499.46, 149229.12, 44023.46, 149508.12]`，52.4 m × 27.9 m | BASE-FB 层 `81432`–`81435`，`[44612.19, 149381.33, 45136.19, 149660.33]`，同样 52.4 m × 27.9 m |
| 轴线范围 | 3 轴–8 轴、C 轴–E 轴；3、8 轴外各挑 950 mm，C 轴外 1000 mm，E 轴外 900 mm | 相对轴线的位置与 05/33 完全一致（3 轴外 950、C 轴外 1000） |
| 板底标高 | `80C08` “筏板板底标高-3.100m”（紧贴板号下方）；说明 `80B5F` | 说明 `A8257` “水池筏板基础的板底标高-3.100m” |
| 混凝土 | 无 | `6B8DC` C35；大样内 `6C5AF` “混凝土:C35;抗渗等级:P8” |
| 配筋 | 无 | 钢筋文字 φ20@100×13、φ18@100×14、φ18@140×4、φ14@150×7、φ14@100×2；类别文字“板顶筋”10、“板底通长筋”7、“板底附加筋”13、“板顶附加筋”10 |

要点：
- 筏板轮廓不是闭合多段线，而是 4 条 LINE；板号靠引线指到轮廓内。
- 两张图上轮廓相对轴线的位置相同，可以确认是同一构件的两次出现。
- 筏板钢筋的标注方式与楼层板不同（按最近距离只对上 31/40，垂距中位数 7.4 单位），需要单独的规则，第一阶段只列出原文和 handle。
- 05/33 的部分文字里钢筋符号被读成不可见字符（如 `6F53B` “B:5?25;T:9?25 5/4”），读入时要归一。
- 06/33 上抗渗等级有 P6（说明 `6B8DE`）和 P8（大样 `6C5AF`）两种写法。工具两处都保留，不替图纸做取舍。

---

## 3. 数据模型

### 3.1 分层

| 层 | 内容 | 谁写 | 存哪 |
|---|---|---|---|
| 确定性事实层 | `column_instance`、`schedule_row`、`slab_field`、`slab_panel`、`slab_instance`、两类覆盖事实 | 两个工具（规则计算），经批准的 Ground writer | Ground，追加写，旧值用撤回修订 |
| 辅助提议层 | 标高名称归并、说明条款拆解的结果 | 工具内的 LLM 辅助阶段，校验通过后 | 与确定性事实分开（见 7.3），永不写进上面那些事实的值里 |
| 建筑模型对象层（第二阶段） | ColumnType / ColumnDesignSegment / ColumnRun、SlabType / SlabInstance | 编译器 builder → 导入器 → Ledger | 已有通道 |

工具返回时把两层合在一起给模型看，但每个字段都标明出处。

**2026-11-10 更新**：确定性事实层增加一类 `cross_sheet_value`。它记录代码从同一套图的别的图上得出的取值（例如柱的混凝土强度等级来自 01/33 的强度等级表），适用范围由代码逐项核对后才写，由两个工具各写各的。上面五种事实的字段不变。形状见 `docs/cross-sheet-completion-design.md` 5.3。

### 3.2 通用字段约定

- 坐标：`bbox`、`outline` 一律用 DWG 世界坐标（图面单位），与 presenter-view 一致，这样点选和证据框不用换算。
- 尺寸：`*_mm` 字段是真实毫米，只在比例确认后才给；比例未确认时这些字段为 null，并带 `unit_unresolved`。
  - **2026-11-10 更新**：这一条对柱不变。对板改为：视图的比例没有证实时，板读图器只返回图级的 `slab_field`，不出区格（见 6.3 的更新）。
- 每个属性的形状：`{"value": …, "raw": 原文, "basis": 规则名, "handles": […], "provenance": "deterministic" | "llm_assisted", "assist_ref": …}`。
  - **2026-11-10 更新**：`provenance` 增加第三个值 `cross_sheet`（代码从别的图得出，不是模型结果）。这类属性多带 `source_drawing_id`、`source_formal_number`（值来自哪张图）和 `value_ref`（对应的 `cross_sheet_value` 事实）。
- 状态用枚举，不给数值置信度。另给一个三档的 `confidence_class`，由状态机械映射：

| confidence_class | 条件 |
|---|---|
| high | 绑定唯一、比例确认、与柱表或说明交叉一致 |
| medium | 绑定唯一但缺少交叉校验（如柱表没有该号），或取的是图纸默认值 |
| low | 存在歧义、冲突，或含 LLM 辅助字段 |

- 每条事实都带 `scope.drawing_ref = "drawing:<图号>"` 和 `value.source = {drawing_number, drawing_title, handle, bbox}`。现有的 `resolve_fact_boxes` 靠这两处把事实引用解析成图上的框。

### 3.3 柱

**`column_instance`**：某张柱平面图上的一个柱轮廓。
- 稳定键：`stable_id("ground.column-instance", project_ref, drawing_id, 轮廓锚点 handle)`。由多条 LINE 围成的柱，用其中最小的 handle 作锚点。

```json
{
  "fact_kind": "column_instance",
  "scope": {"project_ref": "<project>", "drawing_ref": "drawing:57C41", "discipline": "structure"},
  "value": {
    "drawing_id": "57C41", "formal_number": "08/33", "view_key": "primary",
    "mark": {"value": "KZ-1", "mark_key": "KZ1", "state": "bound_adjacent",
             "handles": ["4B4F0"], "provenance": "deterministic"},
    "outline": {"kind": "rect", "handles": ["4B496"],
                "bbox": [38072.3, 148078.1, 38079.3, 148085.1]},
    "center": [38075.8, 148081.6],
    "section_mm": {"b": 700, "h": 700, "basis": "outline_times_unit_factor"},
    "unit_factor": {"mm_per_unit": 100, "basis": ["title_scale_text", "axis_dimension_mode"],
                    "scale_text_handle": "58A98", "dimension_checks": ["4B939", "4B93F", "4B945"]},
    "grid": {"x_axis": "1", "y_axis": "A", "offset_mm": [110, 110]},
    "elevation_range": {"raw": "基础顶面至标高7.750m", "handles": ["58A97"],
                        "lower": {"name": "基础顶面", "value_m": null},
                        "upper": {"name": null, "value_m": 7.75}},
    "schedule": {"row_refs": ["<schedule_row 引用…>"], "agreement": "agree"},
    "column_run_key": "<building>|1|A|+110|+110",
    "notes": [],
    "handles": ["4B496", "4B4F0"],
    "confidence_class": "high",
    "source": {"drawing_number": "57C41", "drawing_title": "基础顶面至标高7.750m柱平面定位图",
               "handle": "4B496", "bbox": [38072.3, 148078.1, 38079.3, 148085.1]}
  }
}
```

`mark.state` 取值：`bound_leader`（引线）、`bound_adjacent`（互为最近）、`ambiguous`（列出候选）、`unlabeled`。
`schedule.agreement` 取值：`agree`、`conflict`、`no_schedule`、`mark_alias_conflict`。

**`schedule_row`**（沿用现有事实类型和稳定键 `("ground.schedule-row", project_ref, drawing_id, mark, elevation_range)`，值做兼容扩展）：
- 保留现有字段：`kind: "column_schedule_row"`、`mark`、`section`、`elevation_range`、`rebar_text`、`evidence_refs`、`cad_entity`、`copied_to_plan: false`、`state`。
- 新增字段：
  - `style: "section_detail"`、`mark_key`、`section_mm: [b, h]`。
  - `elevation: {lower, upper}`，形状同上。
  - `longitudinal: {raw, count, bar_code, diameter_mm}`、`stirrup: {raw, diameter_mm, spacing_dense_mm, spacing_mm}`、`side_bars: [{raw, handle}]`。
  - `header_mark`（表头柱号）、`detail_handle`、`handles`、`source`。
- 钢筋等级代号只做原样归一（如 `%%139` → 记代号 139 并保留原文），不擅自翻译成牌号。代号到牌号的对照要有总说明里的图例证据。

**柱类型**：不单独存事实。在工具输出里按（mark_key、标高段）聚合 `schedule_row`，加上实例数。第二阶段对应 ColumnType。

**`column_extraction_coverage`**：每张图一条。内容是轮廓数、绑定数、无号数、歧义数、柱表格数与解析数、一致数与冲突数、未覆盖项（如 YBZ 45 个、子图轴网未解）。状态一律不高于 `partial`，除非全部计数闭合。

### 3.4 板

**`slab_field`**：一个板平面视图的“图纸级规定”。稳定键 `("ground.slab-field", project_ref, drawing_id, view_key)`。

```json
{
  "fact_kind": "slab_field",
  "value": {
    "drawing_id": "239FD", "formal_number": "19/33", "view_key": "primary",
    "title": {"raw": "标高7.750m处现浇板配筋图", "handle": "247BE"},
    "default_thickness_mm": {"value": 140, "raw": "平面图中未特殊注明的现浇板厚均为140",
                             "handles": ["247C1"], "basis": "sheet_note_default"},
    "default_top_elevation_m": {"value": 7.75, "raw": "其余现浇板面结构标高7.750",
                                "handles": ["247C1"], "basis": "sheet_note_default"},
    "exceptions": [
      {"quantity": "top_elevation_m", "value": 7.7, "scope_kind": "room", "scope_text": "卫生间",
       "raw": "卫生间:7.700", "handles": ["247C1"], "binding": "scope_unlocated",
       "provenance": "deterministic"}
    ],
    "unparsed_clauses": [],
    "panel_counts": {"slab": 272, "void": 8, "unresolved": 1},
    "handles": ["247C1", "247BE"],
    "source": {"drawing_number": "239FD", "handle": "247C1", "bbox": [40939.8, 144739.9, 41070.0, 144745.7]}
  }
}
```

**`slab_panel`**：一块由梁线围出的板区格。
- 稳定键：`("ground.slab-panel", project_ref, drawing_id, view_key, 区格外包相对本视图轴网原点的毫米坐标（取整到 10 mm）)`。用相对轴网的坐标做键，重新导出 DWG 后只要轴网不变，键就不变。

```json
{
  "fact_kind": "slab_panel",
  "value": {
    "drawing_id": "239FD", "view_key": "primary",
    "classification": {"value": "slab", "cues": ["bottom_bar_crossing", "local_h_text"]},
    "geometry": {"bbox": [41628.2, 144921.0, 41645.7, 144944.5], "is_rect": true,
                 "basis": "beam_line_face_decomposition", "boundary_handles": ["…"]},
    "size_mm": [1750, 2350],
    "grid_bay": {"x": ["<轴>", "<轴>"], "y": ["<轴>", "<轴>"]},
    "thickness_mm": {"value": 120, "raw": "h=120", "handles": ["6B9D"], "basis": "local_text"},
    "top_elevation_m": {"value": 7.75, "handles": ["247C1"], "basis": "sheet_note_default",
                        "pending_exceptions": ["卫生间:7.700（范围未在本图标出）"]},
    "rebar": {"bottom": [{"raw": "φ8@150", "text_handle": "…", "bar_handle": "…", "direction": "x"}],
              "top": [], "ambiguous": []},
    "mark": null,
    "handles": ["6B9D"],
    "confidence_class": "high",
    "source": {"drawing_number": "239FD", "handle": "6B9D", "bbox": [41628.2, 144921.0, 41645.7, 144944.5]}
  }
}
```

`classification.value` 取值：`slab`、`void`（附原因：`hole_symbol`、`stair`、`shaft_label`、`h_zero`）、`unresolved`。
`geometry.basis` 明确写出“由梁线推出”，与直接画出的图元区分开。

**`slab_instance`**：图上有编号的板（本项目只有 BPB01）。稳定键 `("ground.slab-instance", project_ref, mark_key)`；多张图上的出现记在 `occurrences`。

```json
{
  "fact_kind": "slab_instance",
  "value": {
    "mark": "BPB01", "mark_key": "BPB01", "slab_kind": "raft",
    "thickness_mm": {"value": 600, "raw": "BPB01 h=600", "handles": ["6EE95"], "basis": "mark_text",
                     "corroboration": [{"drawing_id": "6D8D4", "handle": "6B8DC", "raw": "厚度为600mm"}]},
    "bottom_elevation_m": {"value": -3.1, "raw": "筏板板底标高-3.100m", "handles": ["80C08"],
                           "basis": "adjacent_text",
                           "corroboration": [{"drawing_id": "6DC25", "handle": "80B5F"},
                                             {"drawing_id": "6D8D4", "handle": "A8257"}]},
    "top_elevation_m": {"value": -2.5, "basis": "derived_bottom_plus_thickness"},
    "concrete": {"value": "C35", "raw": "筏板混凝土等级C35", "handles": ["6B8DC"],
                 "basis": "sheet_note_subject_raft", "drawing_id": "6D8D4"},
    "occurrences": [
      {"drawing_id": "6DC25", "outline_handles": ["80B46", "80B47", "80B48", "80B49"], "leader": "6EE94",
       "bbox": [43499.46, 149229.12, 44023.46, 149508.12]},
      {"drawing_id": "6D8D4", "outline_handles": ["81432", "81433", "81434", "81435"],
       "bbox": [44612.19, 149381.33, 45136.19, 149660.33], "matched_by": "same_axis_relative_outline"}
    ],
    "size_mm": [52400, 27900],
    "grid": {"x": ["3", "8"], "y": ["C", "E"], "overhang_mm": {"x_min": 950, "x_max": 950, "y_min": 1000, "y_max": 900}},
    "rebar_texts": [{"raw": "φ20@100", "handle": "…", "drawing_id": "6D8D4"}],
    "source": {"drawing_number": "6DC25", "handle": "6EE95", "bbox": [43551.7, 149527.4, 43573.4, 149530.4]}
  }
}
```

**`slab_extraction_coverage`**：每张图一条，含区格分类计数、`h=` 归属数、配筋文字归属数与歧义数、未覆盖项（悬挑板、未切分的子图）。

**2026-11-10 更新**：`column_extraction_coverage` 和 `slab_extraction_coverage` 各增加 `gaps[]`：本图给不出或给不全的内容，按（视图，字段，需求特征）聚合，每条带处理结果（规则跨图补全、冲突、有候选、不在本套图内、未写明、未解）。形状见 `docs/cross-sheet-completion-design.md` 5.1。现有的未覆盖项字符串保留到下游改完再删。

### 3.5 与建筑模型类的对应（第二阶段）

| Ground 事实 | 建筑模型对象 | 说明 |
|---|---|---|
| `schedule_row`（按柱号加标高段） | ColumnType | 截面、配筋 |
| 同一 `column_run_key` 的各图 `column_instance` | ColumnRun | 身份 = 轴号 + 偏移 |
| 每个与实例范围重叠的柱表标高段 | ColumnDesignSegment | 上下标高取柱表段 |
| `slab_field`（默认板厚）或局部 `h=` | SlabType | `thickness_basis` 沿用现有取值 `sheet_slab_thickness_definition_text` |
| `slab_panel`（classification=slab）、`slab_instance` | SlabInstance | 无号板的 `member_mark` 为 null |

---

## 4. 确定性算法

所有步骤都是纯函数：输入是一张图的实体列表、图框、轴线观测；输出是普通字典。不读写 Ground，不调用 LLM。

### 4.0 公共步骤

1. **读实体**。来源是 `presenter-view/sheets/<图号>/{index.json, entities.jsonl}`。统一做文字归一：去掉 MTEXT 格式码（`\A1;`、`{\W0.70;…}`）、`%%13x` 转义保留代号、不可见的钢筋符号字符记为“符号未识别”并保留原文。
2. **子图切分**。
   - 找图名：字高明显大于说明文字、下方有图名底线、旁边有比例文字的文字。
   - 同一底线上或上下紧邻（间距不超过 1.5 倍字高）的图名片段合并成一个图名（解决 11/33 的两段式图名）。
   - 每个图名向上取最近的一簇轴线和图形作为一个子图；每个子图单独建立“轴号 → 坐标”表。
   - 一张图只有一个平面时退化为整图。
3. **定比例**。
   - 证据一：图名旁的 “1:N” 文字。
   - 证据二：尺寸线两端都落在相邻轴线上的尺寸，取“文字 ÷ 间距”的众数，至少 3 个样本。
   - 两者一致才给 `mm_per_unit`；不一致或缺一，记 `unit_unresolved`，后续不输出毫米值。
   - 柱表大样的比例单独求：用“b×h 文字 ÷ 大样外框”，各格一致才采用。
4. **图层角色**。BEAM、COLU、HOLE 等是 PKPM 的标准图层名。图层名只作为“角色先验”，放进方言包（`get_dialect_pack()`）做成可配置的表；每个角色再用几何条件复核（柱轮廓要闭合且尺寸合理，洞口符号要覆盖区格等）。换一套图层命名的图纸时改表，不改算法。

### 4.1 柱平面

1. 取柱轮廓：
   - 柱层的闭合多段线。
   - 首尾相接成环的 LINE（端点容差 0.02 单位）。
   - 圆柱取 CIRCLE（本项目没有，按规则保留）。
2. 过滤：
   - 尺寸换算成毫米后在 150–2500 之间。
   - 位于柱表区域内的轮廓（大样层、表格线围住的范围）不算平面柱。
3. 取柱号文字：`^(KZ|KZZ|XZ|GZ|LZ|QZ|Z)-?\d+[A-Za-z]?$`。保留原文，另存归一键（去连字符、转大写）。
4. 绑定，按先后顺序：
   - 引线：一端在文字旁（不超过 1.5 倍字高），另一端落在轮廓内或边上。
   - 互为最近：文字与轮廓互为最近邻，间距不超过 1.5 单位（按比例折算），且次近的轮廓至少远一倍。
   - 其余：一个轮廓有多个候选记 `ambiguous`，没有候选记 `unlabeled`。不借用别处的柱号。
5. 轴网定位：取所在子图里最近的数字轴和字母轴，记带符号的偏移毫米值。子图没有轴网时 `grid` 为 null。
6. 标高范围：解析所在子图的图名。四种句式：
   - “标高A至标高B”。
   - “A至名称（标高X）”。
   - “名称至名称（标高X）”。
   - “标高A处”。
   - 名称端点保留名称；括号里带数字的同时记数字。
7. 柱旁说明：说明层里含“此柱”的文字按引线或最近柱绑定，原文引用，放进 `notes`，不改柱表值。
   - 08/33 上有 7 处：“此柱箍筋全高加密”4 处（`A8761`、`A876E`、`A8775`、`A877C`），“此柱箍筋在标高4.150m至标高7.750m间全高加密”3 处（`A87FC`、`A8800`、`A8804`）。
   - 绑定规则本次未实测，实现时要先核对这 7 处。
8. 跨图归并：同一建筑内“轴号 + 偏移”相同（容差 50 mm）的实例给同一个 `column_run_key`。

### 4.2 柱表（截面大样式）

1. 找柱表区域：图名含“柱配筋表”，或区域内同时有表格线和大样层外框。
2. 重建网格：把表格层的 LINE 和多段线全部拆成线段；长竖线分出“柱列”，长横线分出“行”。
3. 对每个大样外框：
   - 找它所在的格。
   - 取格内的四行文字：柱号、b×h、纵筋（`^\d{1,2}(%%13\d|Φ|φ)\d{2}$`）、箍筋（`(%%13\d|Φ|φ)\d{1,2}@\d{2,3}(/\d{2,3})?`）。
   - 取侧边筋标注。
4. 标高范围：取大样格正下方“标高”子行里的文字，不限图层，分隔符接受 “-”“~”“至”，负数可带括号。端点是名称时保留名称。
5. 校验：
   - 列表头柱号与格内柱号不同 → `mark_alias_conflict`，两个都记。
   - 同一柱号各段应首尾相接，有缺口或重叠 → 记入覆盖事实。
   - 四行文字缺行 → 该行 `state: "unresolved"`，附原因。
6. 回退：如果图上是行列式柱表（有“柱名 / 标高 / b×h”表头），继续用现有的 `harvest_column_schedule`。

### 4.3 平面与柱表交叉

1. 对每个实例：找柱号归一键相同、标高范围有重叠的柱表行。
2. 比较“轮廓毫米尺寸”和“柱表截面”：相等 → `agree`；不等 → `conflict`（两边都保留）；柱表没有这个号 → `no_schedule`。
3. 别名提示：平面上有而柱表没有的柱号，如果序号相同、前缀不同、截面相同（LZ-36 对 KZ-36），加一条 `mark_alias_conflict` 提示。不自动合并，等人确认。

### 4.4 板：说明解析

1. 取本子图说明区的文字（说明层，编号开头的条款）。
2. 用规则取默认值：
   - 板厚：`(未(特殊)?注明的?)?现浇板厚均为(\d+)`。
   - 标高：`现浇板面结构标高(-?\d+\.\d+)`、`结构标高[:：]\s*(-?\d+\.\d+)`。
3. 用规则取例外条款（“卫生间:7.700”“N-M轴…标高X”“…板面标高X”），记 `scope_kind`（房间名 / 轴线范围 / 其他）、`scope_text`、数值、原文。
4. 含“标高”“板厚”“h=”和数字、但规则没有吃掉的句子，原文放进 `unparsed_clauses`。这是 5.2 节辅助点的输入。
5. “建筑找坡标高”“结构找坡”等字样原样记进 `elevation_kind`，不当作结构板面标高使用。

### 4.5 板：区格划分与判别

1. 取边界线段：梁线（实线和虚线）、墙线、柱轮廓，范围是子图轴网外扩一个开间。
2. 坐标吸附（容差 0.06 单位）后建立网格，线段覆盖到的格边标为“挡住”。
3. 求连通域，每个连通域是一个面。
4. 面的归类：
   - 碰到范围边界 → 外部。
   - 等效宽度（2×面积÷周长）不超过 650 mm → 梁或墙自身。
   - 与柱轮廓重合 → 柱。
   - 其余 → 板区格。不设面积下限。
5. 判别：
   - 有“无板”线索（洞口折断线符号覆盖本格、楼梯交叉线、“楼梯 / 电梯井 / 风井”文字、`h=0`）→ `void`。
   - 否则有“有板”线索（板底筋穿过、`h=N`、板面筋穿过）→ `slab`。
   - 都没有 → `unresolved`。不猜。
6. 取属性：
   - 板厚：格内有 `h=N` 用它（`local_text`），否则用图纸默认（`sheet_note_default`）。
   - 板面标高：先取图纸默认。
     - 轴线范围类的例外，范围能在本子图轴网上定位的，落在范围内的区格改用例外值。
     - 房间名类的例外，只有当图上有同名文字落在某区格内才套用；否则保持默认，并在 `pending_exceptions` 里写明“范围未在本图标出”。
7. 编号板和区格的关系：筏板不走区格划分（见 4.7）。

### 4.6 板：配筋归属

1. 钢筋线：板底筋层、板面筋层的多段线。文字：对应文字层里含 “@” 的文字。
2. 文字归属钢筋线的条件：
   - 文字方向与钢筋线主段平行。
   - 垂距在 1–4 单位之间（实测稳定在 2.3）。
   - 文字中心沿钢筋方向的投影落在钢筋线范围内。
   - 满足条件的只有一条 → 绑定；多条 → 记 `ambiguous` 并列出候选。
3. 钢筋线归属区格：钢筋线主段穿过区格内部（进入深度超过 2 单位）即算该区格的配筋。一条钢筋线可以属于多个区格。
4. 负筋伸出长度（标注层的 800、900、1000、1100 等数字）按最近的负筋线绑定，原文保留。
5. “板面通长筋 / 板面附加筋”等类别文字只作标签记录。

### 4.7 板：有编号的板（筏板等）

1. 取板号文字：`^(LB|WB|XB|YXB|PTB|BPB|LPB|B)-?\d+`，可带 ` h=\d+`。
2. 找轮廓：板号的引线末端所在的闭合区域（板边线层的 LINE 闭环或闭合多段线）。没有引线时，取包含板号文字中心的最小闭合区域。找不到 → `outline_unresolved`，只记文字。
3. 板底或板面标高：板号附近（同一引线旁或轮廓内）含“板底标高 / 板面标高”的文字。
4. 说明佐证：同图或关联图说明里主语是“筏板”的条款（厚度、混凝土等级、板底标高）。数值与板号文字一致时记为 `corroboration`；不一致时两处都保留并标 `conflict`。
5. 跨图同一构件：两张图上轮廓相对轴线的位置和尺寸一致（容差 50 mm）→ 记进同一个 `slab_instance` 的 `occurrences`。
6. 板顶标高 = 板底标高 + 板厚，标明 `derived`。06/33 上有一个 “-2.500” 的标高文字（`6BFA1`），位置是否对应筏板顶面尚未核对，核对前不作为证据引用。

### 4.8 本期明确不做

- 墙边缘构件 YBZ（07/33 上 45 个），应归剪力墙工具。
- 悬挑板、雨篷（YP1–YP3）。
- 筏板钢筋与位置的逐根对应。
- 标高符号（DIM_ELEV）与板区格的降板关系。本期只列出符号和数值。

---

## 5. LLM 辅助点

原则：只在“规则实测到失败、而且语言理解确实能补”的子判断上放辅助；几何问题不交给 LLM。

### 5.1 辅助点 A1：标高名称归并（`level_alias`）

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 第 9、11 节）：A1 保留为独立任务，改四处。候选从全项目证据索引取，选项就是全项目骨架的标高表（封闭）。名称逐字相同且全项目数值唯一的由规则先解（主屋面 22.50），A1 只处理规则定不了的。校验加一道平面核对：绑定到某个标高的柱号必须出现在那个标高对应的视图里。结果同时写成"名称未解"类缺口的处理结果。按业主的模型设定（思考 MAX），A1 在后台任务里运行，实测 12 题 0 错、三遍答案相同，单次 85–117 秒。

- **实测到的失败**：
  - 柱表 210 行里 56 行的端点是名称（35 行“基础顶面”、21 行“楼梯屋面”）。
  - 21 个柱、板视图图名里 6 个靠数字规则解析不了。
  - 同一层有 4 种写法，“主屋面”有 4 种数字。
  - 字符串相等的规则只能把“主屋面（22.500）”这类自带数字的 15 行解决掉。
- **规则先做什么**：收集全项目的“标高名称出现处”（图名、柱表范围、说明）和“带标高数字的句子”，各带 handle。
- **交给 LLM 的问题**：哪些名称指同一层；每一组对应哪一句里的哪个数字；该数字有没有轴线范围限定。
- **候选**（封闭）：
  - `mentions[]`：`{id, text, drawing_id, kind: title|schedule_range|note}`。
  - `literals[]`：`{id, text, drawing_id}`，只含带数字的原句。
  - 不给坐标。
- **回答格式**：

```json
{"groups": [
  {"mention_ids": ["m3", "m7", "m12"],
   "bindings": [{"literal_id": "l4", "value_text": "26.200", "axis_from": "1", "axis_to": "2"},
                {"literal_id": "l9", "value_text": "31.600", "axis_from": "9", "axis_to": "10"}]}
]}
```

- **校验**（任何一条不过就丢弃该组或该绑定）：
  - 所有 id 必须在候选里；一个 mention 只能进一个组。
  - `value_text` 必须是被引用句子的子串，并且是合法标高数字。
  - `axis_from`、`axis_to` 必须出现在被引用句子里，并且是项目轴号。
  - 同一组在同一轴线范围内绑定了两个不同数字 → 标 `conflict`，不采用任何一个。
  - 数字的性质（结构标高、建筑找坡标高、范围值）由规则按关键词判定，不采信 LLM 的说法。
- **校验通过后规则接着做**：柱表行或图名的名称端点，按柱所在轴号落在哪个范围取对应数值。写入 `elevation.upper.value_m`，标 `provenance: "llm_assisted"`，带 `assist_ref` 和被引用句子的 handle；`raw` 和 `name` 保持不变。来源是“建筑找坡标高”的，另标 `elevation_kind: "architectural"`。
- **回退**：辅助不可用、超时、校验失败时，名称端点保持 `value_m: null`，输出带 `named_level_unresolved` 计数。其余结果不受影响。

“基础顶面”通常没有任何一句话给出数值（它取决于各基础的顶标高）。预期 A1 对这 35 行给不出绑定，它们保持未解。这是正确结果，不算失败。

### 5.2 辅助点 A2：板说明例外条款拆解（`slab_note_clause`）

- **实测到的失败**：
  - 11 条板说明里，默认板厚规则全中，默认标高规则直接命中 6 条。
  - 带范围的例外条款 6 条加屋面找坡区间 1 条，句式各不相同（“卫生间:7.700;其余…”、“电梯机房,排烟机房板面标高22.450”、“1-2轴楼梯电梯屋面为建筑找坡标高26.200”、“9-10轴楼梯电梯楼面结构标高28.250”、“屋面标高见22.500-23.000”）。
  - 每加一个项目就要加规则。
- **规则先做什么**：4.4 节的规则先跑；只有 `unparsed_clauses` 非空的图才触发辅助。
- **候选**：`clauses[]`：`{id, text}`（未解析的原句）；`axes[]`：本子图轴号；`room_labels[]`：本子图上出现的房间或部位文字（可能为空）。
- **回答格式**：

```json
{"items": [
  {"clause_id": "c1", "quantity": "top_elevation_m", "value_text": "22.450",
   "scope_kind": "room", "scope_texts": ["电梯机房", "排烟机房"]}
]}
```

  `quantity` 取 `top_elevation_m`、`thickness_mm`、`other`；`scope_kind` 取 `default`、`room`、`axis_range`、`other`。
- **校验**：
  - `clause_id` 在候选内，枚举值合法。
  - `value_text` 是该句子的子串，并且是数字。
  - 每个 `scope_text` 是该句子的子串。
  - `axis_range` 的轴号必须在 `axes[]` 里。
- **校验通过后**：写成 `slab_field.exceptions[]` 的一项（`provenance: "llm_assisted"`），再走 4.5 节第 6 步的规则绑定。房间名在图上找不到对应文字时，仍然是 `scope_unlocated`，不让 LLM 指定是哪几块板。
- **回退**：条款原文留在 `unparsed_clauses`；所有区格用默认值，并在 `pending_exceptions` 里提示“本图有未解析的例外条款”。

### 5.3 不设辅助的地方（及原因）

| 问题 | 实测 | 结论 |
|---|---|---|
| 柱号与轮廓绑定 | 引线加互为最近：08/33、09/33、10/33 为 198/198，33/33 有引线的 18 个 | 规则足够 |
| 柱表解析 | 210/211，剩 1 格放宽图层后可解 | 规则足够 |
| LZ-36 与 KZ-36 是否同一根柱 | 1 例 | 规则能发现；是否合并由人决定，不让 LLM 定 |
| 板区格判别 | 992 个里 3 个无线索 | 标 `unresolved`，不值得调用 |
| 配筋文字归属 | 密集图 21% 歧义 | 属于几何问题，改进规则；剩余歧义列候选 |
| 图名片段合并、视图类型 | 1 例拆分图名；21 个图名按关键词分类全对 | 规则足够 |
| 非 PKPM 图层命名 | 手头只有这一套 DWG，没有失败样本 | 暂不设；拿到第二套图后先量规则失败率再议 |

### 5.4 对共享 LLM 辅助接口的假设与需求

共享机制文档尚未出现，下面是本设计需要的最小接口。两个工具自己不发 HTTP、不持有密钥、不拼装模型参数。

1. **调用形状**（一个入口，供所有工具使用）：

```python
result = assist.run(
    task_id="structure.level_alias",        # 或 "structure.slab_note_clause"
    prompt_version="1",
    instructions="<固定任务说明>",
    candidates={...},                         # 只含 id、原文、图号、轴号
    answer_schema={...},                      # JSON Schema
    budget={"timeout_s": 20, "max_calls": 1},
)
# result.status: completed | unavailable | timeout | invalid_output | disabled
# result.answer: 通过 schema 校验的 JSON；其余状态为 None
# result.meta: {model, cache_hit, call_ref, prompt_hash}
```

2. **缓存与复现**：缓存键 = 哈希（task_id、prompt_version、模型名、candidates 与 schema 的规范化 JSON）。测试里能注入假提供方或回放文件；有一个全局开关能禁用真实调用（现有 `CDM_IR_REAL_LLM_DISABLED` 是同类做法）。
3. **校验分工**：共享层负责 JSON 与 schema 校验、超时、重试；本设计的任务模块负责 5.1、5.2 节列出的业务校验。希望共享层直接提供 `cdm_ir/llm/task_runner.py` 里已有的四个校验器（候选封闭、数值逐字、文本子串、枚举）。
4. **结果落库**：需要一个“辅助提议”存储位置，满足：
   - 可用引用（`assist_ref`）指向。
   - 追加写、可撤回。
   - 记录 prompt 版本、模型、候选哈希、通过与丢弃的条目。
   - 不与确定性事实同类型。
5. **预算**：
   - 现有同类工具的超时是 30 s，会话上限 600 s。
   - A1 全项目只需 1 次调用，候选是几十条短句；A2 每张有未解析条款的图 1 次（本项目 5 张）。
   - 需要共享层明确一点：辅助是在工具调用内同步执行，还是首次调用后台执行、后续调用读取已落库的提议。本设计两种都能接，默认按“同步，单次不超过 20 s，超时即回退”。
6. **开关**：工具入参里有 `assist`（`auto` 或 `off`）。如果共享机制规定由运行环境统一控制，这个入参可以去掉。
7. **与现有 `cdm_ir.llm` 的关系**：如果共享机制决定复用 `LLMTaskRunner`，A1、A2 可以直接映射为一个 `TaskBatch`，输出用现有的提议信封（`proposals[{field, value_json, evidence_refs, state, reason}]`）。
8. **需要协调的重叠**：A1 的产物（标高名称 ↔ 数值）与 `extract.storey_elevation_system`、编译期 `level_elevation`（目前 18 个 `unresolved_no_llm_proposal`）是同一件事。建议作为一份共享的“标高名称提议”，三处共用，不要各做一套。

### 5.5 对不变量 I1–I9 的核对

| 不变量 | 本设计 |
|---|---|
| I1 确定性优先 | 坐标、handle、数字全部来自规则；LLM 只在候选 id 之间做归并与拆句 |
| I2 辅助可选、有实测依据 | 只有 A1、A2 两处，依据见 5.1、5.2 |
| I3 封闭候选 | 候选带 id，回答引用 id，逐条校验，不过即丢 |
| I4 出处分明 | 字段级 `provenance`；辅助结果单独存放 |
| I5 可降级 | 辅助缺席时，规则结果与关闭辅助时逐字节相同 |
| I6 可复现 | 依赖共享层的缓存与回放 |
| I7 预算 | 全项目最多 1 + 5 次调用，单次 20 s 上限 |
| I8 单一机制 | 工具不自带 HTTP |
| I9 只读与可追溯 | 只读 presenter-view；每个值带 handle |

一处需要说明：`slab_panel` 的几何是“由梁线推出”的，不是直接画出的图元。它仍是确定性结果，但用 `geometry.basis` 标明，避免被当成图上原有的轮廓。

---

## 6. 工具接口

### 6.1 共同约定

- 运行时禁止入参名 path、file、code、command，本设计不使用。
- DSH 会去掉 JSON Schema 里的最大值，所以上限写在代码里：超过时按上限返回，并给中文提示（复用 `paging.clamp_page_limit`，提示形如“limit 80 超过每页上限 40，已按 40 返回”）。上限同时写进用途说明和 L2 提示。
- 输出沿用现有信封（`envelope_output_schema(EXTRACT_DATA_PROPERTIES)`）和现有分页字段。
- `drawing_id` 接受内部图号（`57C41`）或正式图号（`08/33`），用现有的 `resolve_drawing_id` 解析。

### 6.2 `extract.column_extractor`

入参：

| 名称 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `drawing_id` | string | 空 | 空表示全部柱平面图和柱表图 |
| `mark` | string | 空 | 柱号，按归一键精确匹配（“KZ-1”等同“KZ1”，不会匹配到 KZ-10） |
| `elevation_m` | number | 空 | 只返回标高范围包含该值的实例或柱表行 |
| `level` | string | 空 | 按名称端点过滤，如“基础顶面”“楼梯屋面” |
| `result_kind` | 枚举 | `instances` | `instances`、`types`、`schedule_rows` |
| `include_geometry` | boolean | false | true 时附 `outline` 点列；`bbox` 和 `grid` 始终返回 |
| `assist` | 枚举 | `auto` | `auto` 或 `off` |
| `fact_refs` | string[] | 空 | 只展开指定事实（与现有分页工具一致） |
| `page`、`limit` | integer | 1、20 | `limit` 上限 40，超出按 40 |

输出 `data`：
- `items[]`：
  - `instances`：`fact_ref`、图号、图名、柱号、状态、轴号与偏移、截面毫米值、标高范围、柱表一致性、handles。
  - `types`：柱号、标高段、截面、纵筋、箍筋、实例数、`schedule_row` 引用。
  - `schedule_rows`：柱表行。
- `counts`：轮廓数、已绑定、无号、歧义、柱表行数、一致、冲突、别名冲突、名称标高未解数。
- `conflicts[]`：如 LZ-36 对 KZ-36，各带两边的 handle。
- `coverage`：按图的覆盖情况和未覆盖项。
- `assist`：`{status, used_for: [...], call_ref}`。
- `warnings[]`：中文。

写入：`column_instance`、`schedule_row`（柱表行，键与 `extract.column_schedule_table` 相同，幂等）、`column_extraction_coverage`；内容未变的不重复追加；消失的事实写撤回修订。

失败与空结果：

| 情况 | 返回 |
|---|---|
| 编译产物或 presenter-view 缺失 | `precondition_missing`，提示先完成图纸编译 |
| 图号不认识 | `invalid_input`，附可用图号提示 |
| 该图只有无号的柱底图（如板图） | 空结果，`reason: no_column_marks_on_sheet`，提示改查 08/33–11/33 |
| 比例无法确认 | 仍返回实例（bbox、柱号），毫米字段为 null，`warnings` 含 `unit_unresolved` |
| 子图没有轴网 | 实例照常，`grid: null` |
| 辅助不可用 | 正常返回，`assist.status` 标明，名称标高保持未解 |

### 6.3 `extract.slab_extractor`

入参：

| 名称 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `drawing_id` | string | 空 | 空表示全部板平面图，加上有板号的基础图 |
| `mark` | string | 空 | 板号（如 BPB01） |
| `elevation_m` | number | 空 | 按板面标高过滤（容差 1 mm） |
| `result_kind` | 枚举 | `fields` | `fields`、`panels`、`instances` |
| `classification` | 枚举 | 空 | 只对 `panels` 有效：`slab`、`void`、`unresolved` |
| `include_geometry` | boolean | false | true 时附区格或轮廓的点列 |
| `assist` | 枚举 | `auto` | 同上 |
| `fact_refs` | string[] | 空 | 同上 |
| `page`、`limit` | integer | 1、20 | `limit` 上限 40 |

默认返回 `fields`（每张图一条摘要），因为一张图可能有近 300 个区格；模型要细看某张图时再用 `result_kind: "panels"` 加 `drawing_id` 翻页。

输出 `data`：
- `items[]`：
  - `fields`：图号、图名、默认板厚、默认标高、例外条款、未解析条款、区格计数。
  - `panels`：`fact_ref`、分类与线索、bbox、毫米尺寸、轴间位置、板厚及出处、标高及出处、配筋原文。
  - `instances`：板号、板厚、板底和板顶标高、混凝土、各图上的出现、轴线范围。
- `counts`、`coverage`、`assist`、`warnings`：同柱工具。
- **2026-11-10 更新**（两个工具相同，`docs/cross-sheet-completion-design.md` 5.4）：输出增加 `gaps[]`；条目增加跨图取值（柱和板的 `concrete_grade`；带号板另有 `impermeability`、`cushion`），带来源图号和句柄；冲突时值为空并列出各处说法。入参 `assist` 已按实施决定去掉。

写入：`slab_field`、`slab_panel`、`slab_instance`、`slab_extraction_coverage`。

失败与空结果：
- 图上没有板说明也没有板号 → 空结果，`reason: no_slab_definition_on_sheet`。
- 多子图且轴网未解 → 只返回 `fields`，区格计数为 null，`warnings` 含 `subview_grid_unresolved`。
- **2026-11-10 更新**：视图的比例没有证实 → 只返回该图的 `fields`（图级的 `slab_field`），不出区格，区格计数为 null，原因写 `unit_unresolved`。这里不沿用柱工具"仍返回实例、毫米字段为 null"的做法：板区格的划分和判别用的是毫米阈值（等效宽度 650 mm 等），比例不可靠时区格本身就不可靠。
- 其余同柱工具。

### 6.4 `extract.column_schedule_table` 的配套调整

- 行列式柱表收不到行时，改用 4.2 节的截面大样式解析。这样现有 L2 提示里“先查柱表”的做法在本项目上也成立。
- 覆盖统计里写死的图号 “B01” 改为按实际柱表图计算。
- `extract.structure_schedule_row_extractor` 继续保持占位（见第 11 节待决问题 5）。

---

## 7. 存储与治理

### 7.1 写权限

- 把 `extract.column_extractor`、`extract.slab_extractor` 加入 `APPROVED_GROUND_WRITERS`，从 `_EXTRACT_STUBS` 移除。
- 执行器照现有写法：`_append_facts`、`stable_id`、按 `next_revision_fields` 追加、对消失的事实写撤回修订（参照 `structure_specialist_ground.py` 和轴网工具）。
- 每条事实记 `source_revision`（presenter-view 该图内容哈希加读图库版本）。同一来源重复调用不产生新修订。

### 7.2 事实量

本项目预计新增：`column_instance` 约 292 条（244 + 33/33 的 48）、`schedule_row` 211 条、`slab_field` 约 12 条、`slab_panel` 约 1000 条、`slab_instance` 1 条、覆盖事实约 25 条。总量约 1500 条。

现有 Ground 文件 118 MB，部分查询是全文件扫描（例如导入器的 `schedule_row_facts`）。新增量本身不大，但新代码的查询必须按事实类型加稳定键精确查找。

### 7.3 辅助提议层

- 需要共享机制给出存放位置（见 5.4 第 4 条）。
- 如果共享机制决定放在 Ground 里，本设计要求：
  - 用单独的事实类型（如 `component_assist_proposal`）。
  - 来源标为 LLM，`decision_eligible: false`，`review_route: "model_review_required"`（`structure_extraction_candidate` 已有同样的字段）。
  - 来源文字变化时自动撤回。
- 工具读取时合并展示；`column_instance`、`slab_*` 事实本身的值永不包含辅助结果。

### 7.4 冲突与人工决定

- 图纸内部不一致（LZ-36 对 KZ-36、P6 对 P8、板厚文字与说明不一致）一律两处都保留，记为冲突。
- 工具不裁决。裁决属于人工决定层，或作为审查问题提出。
- **2026-11-10 更新**：跨图找到的不同说法同样全部保留，不设"图面说明优先于总说明"的规则。例：BPB01 的抗渗等级，06/33 图面说明写 P6，04/33 总说明写"本工程" P8，01/33 写"P8 仅用于电梯基坑处"，三张图五句全部列出，记为冲突。模型在冲突上的读法只作为待确认的提示附在旁边，不是取值。

---

## 8. 接入

### 8.1 优先级总览

| 优先级 | 内容 | 依赖 |
|---|---|---|
| P1 | 两个工具可用并写 Ground；2D 点选能认出柱和板；审查问题能用事实引用把柱、板、筏板圈出来 | 读图库、执行器、接线 |
| P2 | 柱、板进入建筑模型和 Ledger（有参数卡）；审查问题能引用模型对象 | 编译器候选、导入器、策略字段 |
| P3 | 3D 显示柱（拉伸体）和板（平板） | 比例修正、标高证据、实体生成 |

### 8.2 2D 点选（P1）

事实带 `handles` 和世界坐标 `bbox`，接入 Ground 显示层即可，不必等 Ledger。`selection_resolve.py` 的改动：

1. 在四张表里登记新类型（`GROUND_DISPLAY_FACT_KINDS`、`GROUND_DISPLAY_TYPE_BY_KIND`、`GROUND_KIND_RANK`、`GROUND_PREVIEW_VALUE_KEYS`）：
   - `column_instance` → `column`。
   - `slab_panel`、`slab_instance` → `slab`。
   - `slab_field` 覆盖整张图，只允许按 handle 命中（与 `axis_grid` 同样处理）。
   - 排序上 `column_instance` 与 `pingfa_mark` 同级，高于 `annotation_group`。
2. 点击柱轮廓或柱号文字：按 handle 命中 `column_instance`。预览字段：柱号、截面、轴号偏移、标高范围、柱表一致性、图号。
3. 柱号带出柱表行：`_schedule_rows_for_marks` 目前只在 Ledger 命中和轴网吸附后调用，要在纯 Ground 分支也调用；匹配改为按归一键相等。
4. 点击板内空白处：新增“点落在外包框内”的命中规则，只对 `slab_panel`、`slab_instance`、`column_instance` 生效，面积小者优先，并排在轴线吸附之前。点到钢筋线或文字时，先按 handle 查，查不到再按点的位置落到区格。
5. 容差按比例折算：`GROUND_POINT_TOLERANCE = 2000`、`GROUND_AXIS_PERP_TOLERANCE = 400`、`GRID_ADOPT_TOLERANCE = 1500` 的注释说是毫米，实际按图面单位比较。在本项目上 400 单位等于 40 m，点在板内会被判成最近的轴线。这些值要除以该图的 `mm_per_unit`。这个修正也影响现有轴线点选，须与轴线点选的负责人一起回归。
6. 更新 L2 提示 `ui.selection.resolve.md`：柱、板命中时返回什么，“Ground 事实、尚未入账”的含义。

P2 之后，柱和板同时有 Ledger 对象。现有逻辑是 Ledger 命中优先，Ground 命中作为补充，不需要再改。

### 8.3 审查问题证据（P1 加 P2）

现状：`review.findings.record` 的证据只接受 `{drawing_id, handles, fact_refs}`，坐标由服务端解析。

P1（不改接口）：
- 新事实带 `scope.drawing_ref` 和 `value.source`，`resolve_fact_boxes` 现有逻辑就能把事实引用解析成框。
- 筏板例子：证据 `{"drawing_id": "05/33", "fact_refs": ["<BPB01 的 slab_instance 引用>"]}`。
- **2026-11-10 更新**：跨图证据一张图一个证据项，框画在原文所在的图上。`cross_sheet_value` 带 `occurrences[]`，按证据项的 `drawing_id` 取对应的框，做法与 `slab_instance` 相同（`docs/cross-sheet-completion-design.md` 4.6）。
- 需要一处小改：让事实可以声明“显示框”。
  - 现有逻辑优先用 `source.handle` 的框（对 BPB01 是板号文字那一小块）。
  - 希望圈出整个筏板轮廓时，在 `value.source` 里加可选的 `display_bbox`；`resolve_fact_boxes` 见到它就用它。
  - `slab_instance` 在多张图上出现时，按证据项的 `drawing_id` 选对应 `occurrences` 的框。
- 更新 L2 提示 `review.findings.record.md`：说明柱、板、筏板可以直接用工具返回的 `fact_ref` 作证据。

P2（小扩展）：
- 证据项增加可选的 `object_refs`（Ledger 对象的稳定键）。
- 解析链：对象 → 它的几何事实 → handles 和 bbox → 框。
- 解析失败的处理与现有 handle 相同（丢弃该证据项，整条没有可解析证据则拒绝）。
- 这需要在 `docs/review-findings-spec.md` 增补一小节。

展示端最小扩展（可选，P3）：框的记录里允许带 `outline` 点列，前端有点列画多边形，没有就画矩形。本项目的柱都是矩形，板区格是直角多边形，P1 用矩形框已经够用。

`ui.reveal_findings` 不用改，它按问题 ID 取已解析好的框。

### 8.4 建筑模型与导入（P2）

路线：让编译器的柱、板候选改用同一套读图库，后面的 builder → `building_objects.jsonl` → 自动导入 → Ledger 都是现成通道。

要改的地方：

1. `observations/candidates.py`、`extractors/column.py`、`extractors/slab.py`：候选由读图库产生。
   - 候选携带模型用的毫米坐标（图面坐标 × `mm_per_unit`，`length_unit: "mm"`）。
   - 同时携带点选用的 `plan_bbox_world`（图面坐标）和实例 handles。
   - `COLUMN_MARK_RE` 改用共享的柱号规则。
   - 板的“没有编号就不是板”改为“有编号，或所在图纸说明给出了默认板厚与标高”。这条规则的改动要负责人确认（见待决问题 1）。
2. `model/builder.py`：
   - 柱的标高段从柱表行取，不只依赖竖向体系。
   - `_candidate_unit_scale` 不再用“坐标大于 100 就是 mm”的猜测，改读候选给出的单位。
3. `vnext/building_model_import.py`：
   - `_MARK_RE` 接受连字符。
   - `slab` 从 `_MARK_REQUIRED` 移出（无号板不再产生 `mark_unbound` 问题）。
   - `schedule_row_facts` 改为按 `mark_key` 精确匹配（现在是整条 JSON 的子串匹配，“KZ-1” 会带出 KZ-10…KZ-16）。
   - `extract_bbox` 优先用对象上的 `plan_bbox_world`。
   - 提升 `QUALITY_STAMP` 触发重导。
4. `validation/policies.py`：
   - column 增加 `bottom_elevation_m`、`top_elevation_m`、`longitudinal`、`stirrup`、`grid_label`。
   - slab 增加 `thickness_mm`、`top_elevation_m`、`bottom_elevation_m`。
5. 重新编译生成 `outputs/**` 由发布流程执行，不在运行时进行。

### 8.5 3D（P3）：可行性的实话

三个阻塞，全部在现有链路里，与柱、板识别本身无关：

1. **比例**：现有模型坐标小了 100 倍。柱截面是真实毫米，若平面位置仍按图面单位当毫米，一根 700 mm 的柱会和整栋楼差不多大。必须先让候选带毫米坐标。这个修正同样影响已有的梁，要一起验证。
2. **标高证据**：`solids/project.py` 规定高度必须同时有楼层引用、基准引用和证据，否则置空。本项目竖向体系为空，所以即使有了柱对象也立不起来。可用的证据是：
   - 柱：柱表 210 行里 154 行两端都是数字（含自带数字的“主屋面（22.500）”），可直接作为该段的上下标高，证据是范围文字的 handle。35 行下端“基础顶面”、21 行上端“楼梯屋面”要等 A1 或人工给值；没有值就按现有规则显示为轮廓或不显示，不编造。
   - 板：每张板图说明给出板面标高和板厚（主楼 7 层齐全）。约 900 个板区格可以生成平板。屋面是找坡区间（22.500–23.000），按下限显示并标记为近似，或不显示，由负责人决定。
   - 筏板：板底 -3.100、板厚 600，顶面 -2.500 是推出值。
   - 需要给实体生成规则加一条：允许“构件自带的标高文字”作为基准和证据，不强制要求楼层表。同时修正 `LADDER_SEGMENT_RE` 以识别“至 / 标高 / m”。
3. **产物生成**：3D 读的是编译产物里的实体。两条路：
   - 重新编译。
   - 把实体放到运行时的 `artifacts/3d_source/<名称>/components/solid_objects/observations.jsonl`（`render3d` 已支持这个位置）。
   - 建议先用第二条做验证，再并入编译流程。

适配器（`shower3d/column.py`、`shower3d/slab.py`）已存在。预计只需小改：板的直角多边形轮廓；柱分段的显示。

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 第 11、12 节）：三维的平面位置和标高证据改为从全项目骨架取。骨架是全套图共用的一张轴网、一张标高表，加每个视图画的是哪一层哪一块。实测：27 个带轴号的平面视图全部配准到一个坐标系，残差不超过 0.002 毫米；同一根柱在不同图上叠合，偏差中位数 0.0 毫米。上面第 2 条说的"允许构件自带的标高文字作为证据"改为"标高表里有出处的一行可以作为高度证据"。按通高柱和柱表行算，主楼 393 段柱里 297 段两端都由代码定；633 个板区格在 6 个标高上直接可立。先走运行时目录验证（该文档 K5），再并入编译流程（K6）。

结论：3D 是独立的第三阶段。先做 P1、P2 不会返工，因为 P3 用的就是 P1 的事实和 P2 的对象。

### 8.6 catalog、宪章、L2 提示、清单重生成

1. `catalog.py`：
   - 从 `_EXTRACT_STUBS` 删掉两行。
   - 新增两个 spec（参照 `_column_schedule_table_spec`：非只读、发出 GroundFact、超时 30 s、分页策略用 `page_policy(40, …)`）。
   - 加入 `APPROVED_GROUND_WRITERS`。
   - 用途说明里写明“每页 limit 最多 40，超出按 40 返回”。
2. `extract_tools.py`：在 `extract_executors` 里绑定两个执行器。
3. `envelope.py`：
   - 新增两个结果整理函数和成功、空结果提示。
   - 删除两条占位恢复提示。
4. L2 提示：
   - 新建 `l2_hints/extract.column_extractor.md`、`l2_hints/extract.slab_extractor.md`。内容包括何时用、不要做什么、分页上限、三种 `result_kind`、“板图无板号时看 fields”、“名称标高未解时不要自行填数”、“冲突要如实报告”。
   - 更新 `extract.column_schedule_table.md`。
5. 技能规格：
   - `skills/specs/drawing.structure_plan.json`、`discipline.structure.json` 加入板工具。
   - `task.column_object.json` 和 `l3/task.column_object.md` 去掉“未启用”的说法。
   - 更新 `l3/drawing.structure_plan.md`。
   - `constitution.grounded.json` 已含两个 ID，无需改。
6. DSH 侧：`desktop/dsh/plugins/cad-tools/src/catalog.ts` 已列出两个 ID，确认无需改动后跑它的测试。
7. 重新生成 `desktop/dsh/fixtures/capabilities.dump.json`（`desktop/dsh/scripts/export-capabilities-dump.py`）；`test_smoke.py` 里的清单一致性检查会强制这一步。

注意：`catalog.py`、`envelope.py`、`extract_tools.py`、多个 L2 提示目前有另一位工程师在改（分页）。第 6 步之前的接线工作要排在那批改动合入之后，由一个人一次完成。

---

## 9. 评测与验收

### 9.1 金样（可人工核对的小样本）

**2026-11-10 更新**：增加跨图金样（规则正例 GX-1 到 GX-12、规则反例 GN-1 到 GN-8）、骨架金样（GK-1 到 GK-10）和三维验收（G3D-1 到 G3D-8），见 `docs/cross-sheet-completion-design.md` 7.2。

柱：

| 编号 | 内容 | 期望 |
|---|---|---|
| GC-1 | 08/33 轮廓 `4B496` | 柱号 KZ-1（文字 `4B4F0`），700×700，1/A 偏移 (+110, +110) mm，范围“基础顶面–7.750”，与柱表一致 |
| GC-2 | 08/33 轮廓 `4B497`（外包 `[38072.3, 148112.5, 38078.3, 148118.5]`） | KZ-2，600×600，1/A 偏移 (+60, +3500) mm |
| GC-3 | 10/33 柱号 `4CD14` | KZ-18，轮廓由 `4C9DB`–`4C9DE` 四条 LINE 组成，700×600；同轴上的另一根柱 `4C9E3` 只绑定它自己的柱号 `4CD48` |
| GC-4 | 11/33 轮廓 `4D4FE` | LZ-36（文字 `4D7FB`），350×350，1/F 偏移 (−65, −3300) mm；`mark_alias_conflict` 指向柱表大样 `5A9F0`（KZ-36） |
| GC-5 | 柱表 KZ-1 | 四行如 2.3 节表格，逐字段相等 |
| GC-6 | 柱表 KZ-4 | 6 个标高段（大样 `5B051`、`5B013`、`5AFD9`、`4E265`、`4E2A4`、`4E2E2`），首尾相接 |
| GC-7 | 柱表 KZ-24 顶格 `505BB` | 500x500，范围“30.400~33.700”（`505F2`） |

板：

| 编号 | 内容 | 期望 |
|---|---|---|
| GS-1 | 16/33 `slab_field` | 说明 `236AE`，板面 4.150，默认板厚 120；板 15 格、无板 9 格 |
| GS-2 | 16/33 大厅区格 `[39467.2, 144824.1, 40255.0, 145382.9]` | `void`，线索含 `h_zero`（`577`）和洞口符号 |
| GS-3 | 16/33 电梯井、楼梯 | 文字 `26467`、`2654F`、`26550`、`26551`、`26469`、`26468`、`2646A`、`2646B` 所在区格全部 `void` |
| GS-4 | 19/33 `slab_field` | 说明 `247C1`，默认 140、7.750；例外“卫生间 7.700”为 `scope_unlocated` |
| GS-5 | 19/33 七处 `h=120` | `6B9D`、`6BB1`、`38E14`、`38E0A`、`6BCD`、`6BD1`、`38E0F` 各归属一个区格，板厚 120，出处 `local_text` |
| GS-6 | 27/33 六处 `h=140` | `3B4D6`、`3B4DB`、`3B4E0`、`3B4E5`、`3B4EA`、`3B4EF` 归属正确；板面标高记为区间 22.500–23.000 |
| GS-7 | 14/33 | 默认 250、-0.050；板 40 格、无板 40 格 |
| GS-8 | BPB01 | 3.4 节示例中的全部字段：板厚 600（`6EE95`，佐证 `6B8DC`）、板底 -3.100（`80C08`，佐证 `80B5F`、`A8257`）、C35（`6B8DC`）、轮廓 `80B46`–`80B49`、3–8 轴 / C–E 轴、06/33 上的第二次出现 |

### 9.2 全量计数（来自实验，作为回归基线）

| 项 | 期望 |
|---|---|
| 08/33、09/33、10/33 柱实例 | 66、66、66，全部绑定 |
| 11/33 平面柱实例 | 46（36 个 KZ、10 个 LZ-36） |
| 33/33 柱轮廓 | 48，其中引线绑定 18 |
| 柱表行 | 211（12/33 98、13/33 95、11/33 18），柱号 36 个 |
| 平面与柱表截面一致 | 08–11/33 的 244 个里，不少于 233 个 `agree`、10 个别名冲突；KZ-18（GC-3）闭合后应为 `agree`，实现时确认 |
| 平面位置数 | 81；跨图换号 0 |
| 柱表段两端为数字 | 154；“基础顶面”35；“楼梯屋面”21 |
| 板区格（7 张主楼层图） | 2.4 节表格 |
| 默认板厚、默认标高 | 2.4 节表格 |

### 9.3 指标

- 实例查全率、查准率（对金样和全量计数）：目标 100%，不允许多出实例。
- 柱号绑定正确率：目标 100%；不能确定的必须标 `ambiguous` 或 `unlabeled`，错绑为 0。
- 柱表行逐字段准确率：目标 100%。
- 板区格判别：从 7 张图各抽 20 格（共 140 格）由结构工程师核对，目标错判 0、`unresolved` 不超过 1%。
- 说明字段（默认板厚、默认标高）：逐图相等。
- 配筋文字归属：稀疏图 100%；密集图错绑为 0，歧义率作为观测值记录（基线 21% 和 2.2%，改进后应明显下降）。
- 辅助：
  - 关闭辅助与辅助不可用时，确定性事实逐字节相同。
  - 校验丢弃的条目有记录。
  - 回放两次结果相同。
  - A1 对“楼梯屋面”给出 1-2 轴 26.200、9-10 轴 31.600 两个带范围的绑定，并标“建筑找坡”。
  - A1 对“基础顶面”不给绑定。
- 幂等：同一来源连续运行两次，第二次不产生新修订。
- 性能：单图规则计算不超过 2 s，全项目不超过 20 s（原型里 7 张板图的区格划分合计不到 1 s）。
- 可追溯：随机抽 30 个字段，每个都能由 handle 在图上圈出原文。

### 9.4 已知难例（测试必须覆盖）

1. 由 LINE 围成的柱（GC-3）和筏板（GS-8）。
2. 一张图多个子图（11/33、29/33、30/33、33/33）以及两段式图名。
3. 标高范围文字在不同图层、用不同分隔符（GC-7）。
4. 图内叫法不一致（GC-4）。
5. 名称标高随位置不同（楼梯屋面 26.200 与 31.600）。
6. 无板号的楼层板；通高大厅 `h=0`。
7. 例外条款的范围在结构图上找不到（卫生间）。
8. 密集板图的配筋文字歧义。
9. 钢筋符号字符读不出来（05/33）。
10. 板图上无号的柱底图不应被当成柱实例。

---

## 10. 工作包

规模：S 不超过 1.5 人日，M 为 2–4 人日，L 为 5–7 人日。文件归属互不重叠，可在同一工作区并行。读图库放在一个新的子包 `cdm_ir/disciplines/structure/extractors/readers/` 里，避开正在被修改的文件。

| 包 | 目标 | 独占文件 | 对外接口 | 验收测试 | 依赖 | 规模 |
|---|---|---|---|---|---|---|
| WP-A 公共底座 | 实体读取与文字归一、比例、子图切分、标高文字解析、编号归一；只读的图纸实体端口 | `readers/__init__.py`、`readers/entities.py`、`readers/scale.py`、`readers/subviews.py`、`readers/levels.py`、`readers/marks.py`、`cdm_ir/capabilities/sheet_entities.py`、`tests/test_readers_common.py` | `load_sheet(port, drawing_id)`、`split_subviews(sheet)`、`unit_factor(view)`、`parse_level_range(text)`、`mark_key(text)` | 12 张平面比例为 100；柱表大样比例 25；11/33 切出 2 个平面加 1 张表；33/33 切出 8 个子图且各有轴网；21 个图名解析结果与 2.3 节一致 | 无 | M |
| WP-B 柱读图 | 4.1–4.3 节 | `readers/column_plan.py`、`readers/column_schedule.py`、`readers/column_bind.py`、`tests/test_column_reader.py` | `read_column_plan(view)`、`read_column_schedule(view)`、`cross_bind(instances, rows)` | GC-1…GC-7；9.2 节柱的计数；合成数据单测 | WP-A 的接口（可先按接口并行） | L |
| WP-C 板读图 | 4.4–4.7 节 | `readers/slab_notes.py`、`readers/slab_faces.py`、`readers/slab_rebar.py`、`readers/marked_slab.py`、`tests/test_slab_reader.py` | `read_slab_notes(view)`、`slab_faces(view)`、`bind_rebar(view, faces)`、`read_marked_slabs(sheet)` | GS-1…GS-8；9.2 节板的计数；合成数据单测 | WP-A 的接口 | L |
| WP-D 工具执行器 | 两个执行器：入参解析、分页与上限提示、事实构造、撤回、输出 | `cdm_ir/capabilities/column_slab_tools.py`、`tests/test_column_slab_tools.py` | `make_column_extractor_executor(port, entity_port)`、`make_slab_extractor_executor(...)`；事实形状按第 3 节 | 用假 Ground 写入器：事实键稳定、二次运行无新修订、撤回正确、limit 超限有中文提示、禁用入参名不出现 | WP-B、WP-C 的接口 | M |
| WP-E 辅助任务 | A1、A2 的候选构造与业务校验；经共享接口调用 | `readers/assist_tasks.py`、`tests/test_column_slab_assist.py`、`tests/fixtures/assist_replay/column_slab/`（新目录） | `build_level_alias_task(...)`、`verify_level_alias(answer, candidates)`、`build_note_clause_task(...)`、`verify_note_clause(...)` | 回放文件驱动：合法回答被采纳；伪造 id、伪造数字、越界轴号被丢弃；提供方不可用时回退 | 共享 LLM 机制定稿；WP-B、WP-C 的候选结构 | M |
| WP-F 接线 | 8.6 节全部；6.4 节柱表工具的配套调整 | `cdm_ir/capabilities/catalog.py`、`extract_tools.py`、`envelope.py`、`p1_extractors.py`、`l2_hints/extract.column_extractor.md`（新）、`l2_hints/extract.slab_extractor.md`（新）、`l2_hints/extract.column_schedule_table.md`、`skills/specs/drawing.structure_plan.json`、`skills/specs/discipline.structure.json`、`skills/specs/task.column_object.json`、`l3/task.column_object.md`、`l3/drawing.structure_plan.md`、`desktop/dsh/fixtures/capabilities.dump.json` | 无新接口 | 清单一致性检查通过；两个能力为启用状态；`extract.column_schedule_table` 在本项目返回 211 行 | WP-D；**必须排在分页改动合入之后，单人串行** | M |
| WP-G 2D 点选 | 8.2 节 | `cdm_ir/vnext/selection_resolve.py`、`l2_hints/ui.selection.resolve.md`、`tests/test_selection_column_slab.py` | 无新接口 | 点 `4B496` 或 `4B4F0` 得到 KZ-1 及其 4 条柱表行；点 16/33 某板区格内部得到该区格；点大厅得到 `void`；原有轴线点选回归通过（含比例折算） | 第 3 节事实形状（可用夹具先行） | M |
| WP-H 审查证据 | 8.3 节 | `cdm_ir/review/evidence_boxes.py`、`cdm_ir/capabilities/review_findings_tools.py`、`l2_hints/review.findings.record.md`、`docs/review-findings-spec.md`（增补小节）、`tests/test_review_evidence_components.py` | 证据项可选字段 `object_refs`；事实可选字段 `source.display_bbox` | 用 BPB01 的事实引用记录问题，05/33 上得到筏板轮廓框，06/33 上得到对应框；`object_refs` 解析与拒绝路径 | 第 3 节事实形状；`review_findings_tools.py` 正在被修改，排在其后 | S（P1 部分）加 S（P2 部分） |
| WP-I 编译器候选与建模 | 8.4 节第 1、2 项 | `cdm_ir/observations/candidates.py`、`extractors/column.py`、`extractors/slab.py`、`extractors/column_projection.py`、`extractors/slab_projection.py`、`cdm_ir/model/builder.py`、`tests/test_building_model_columns_slabs.py` | 候选新增 `plan_bbox_world`、`length_unit` | 在 `/tmp` 副本上重建：ColumnRun 81 个（另计 33/33）、ColumnDesignSegment 与柱表段对应、SlabInstance 约 900 加筏板 1；梁对象数量不变 | WP-B、WP-C | L |
| WP-J 导入与策略 | 8.4 节第 3、4 项 | `cdm_ir/vnext/building_model_import.py`、`cdm_ir/validation/policies.py`、`tests/test_building_model_import_columns_slabs.py` | 策略新增字段 | “KZ-1”只带出 KZ-1 的柱表行；无号板不产生 `mark_unbound`；几何事实的 bbox 是图面坐标 | WP-I 的对象形状（可按约定并行） | M |
| WP-K 3D | 8.5 节 | `cdm_ir/extractors/common/storey_height.py`、`extractors/common/level_elevation.py`、`extractors/common/vertical_system.py`、`cdm_ir/vertical/view.py`、`cdm_ir/solids/project.py`、`disciplines/structure/shower3d/column.py`、`disciplines/structure/shower3d/slab.py`、`cdm_ir/vnext/render3d.py`、`tests/test_solids_columns_slabs.py` | 实体的标高证据可来自构件自带文字 | 154 个数字标高段的柱立起来，高度等于柱表范围；主楼各层板在说明标高处；名称标高未解的不立体；梁的尺度与柱一致 | WP-I、WP-J；比例修正对梁的回归 | L |

**2026-11-10 更新**（`docs/cross-sheet-completion-design.md` 第 8 节）：

- WP-D 增量：写 `cross_sheet_value`、覆盖事实加 `gaps[]`、条目带跨图取值（该文档 X4）；3D 批次再加"构件事实带统一坐标系位置"（K2）。
- WP-E 增量：A1 的候选和核对改用骨架；新增跨图通读等任务；模型调用在后台任务里运行（X7、X9）。
- WP-F、WP-H、WP-G 各有小增量（X6、X5、K4）。
- WP-K 改为接全项目骨架：先做运行时旁路验证和降级显示（K5），再并入编译链（K6）。验收里"154 个数字标高段的柱立起来"按新的口径是"主楼 297 段两端有出处的柱段立起来"。
- 新增读图库文件 `readers/skeleton.py`、`readers/evidence_index.py`、`readers/gaps.py`、`readers/cross_sheet_rules.py`、`readers/statement_scope.py`，由新工作包独占，不改 WP-A、WP-B、WP-C 的文件。

并行关系：
- 第一批同时开工：WP-A、WP-B、WP-C（B、C 先按 A 的接口约定写），WP-G、WP-H（按第 3 节事实形状用夹具写）。
- 第二批：WP-D（B、C 接口稳定后），WP-E（共享 LLM 机制定稿后）。
- 第三批：WP-F（串行，等分页改动合入）。到这里 P1 完成。
- 第四批：WP-I、WP-J 并行（P2），然后 WP-K（P3）。

---

## 11. 风险与待决问题

### 11.1 风险

1. **比例错 100 倍是全局问题**。它影响柱板识别阈值、点选容差、轴网吸附、现有梁对象和 3D。本设计在新代码里按证据定比例，但点选容差和梁的修正会改变现有行为，必须联合回归。
2. **板的身份规则改变**。“没有编号就不是板”与本项目全部楼层板无号的事实冲突。改规则会影响别的项目（有板号的图）。本设计的折中：无号板以“板区格”身份存在，并标明出处是图纸默认值。需要负责人确认。
3. **板区格依赖梁线图层**。梁线画在别的图层、梁线断开或有斜梁时，网格法会漏分或错分（原型只处理水平和竖直线段，本项目斜线为 0）。对策：图层角色放方言包；出现斜线时该子图降级为只出 `slab_field`，并给出提示。
4. **多子图图纸**。子图切分是柱、板在 11/33、29/33、30/33、33/33 上正确的前提，本次只验证了问题存在，切分算法还没有原型。安排在 WP-A 里优先做，并以 33/33 作为验收。
5. **名称标高**。“基础顶面”多数情况下没有文字给值；“楼梯屋面”的数值是建筑找坡标高，不是柱顶结构标高。3D 和高度相关的审查结论必须带着这个限定。
6. **并发修改**。`catalog.py`、`envelope.py`、`extract_tools.py`、`intake_tools.py`、`review_findings_tools.py`、若干 L2 提示正在被别人修改。本设计通过新建文件避开大部分冲突，剩下的集中在 WP-F、WP-H，并要求排在其后。
7. **Ground 体量与扫描**。文件已有 118 MB，新增约 1500 条。新代码不得做全文件子串扫描。
8. **只有一套图**。所有“规则足够”的结论都来自这一套 PKPM 出图。换设计院、换软件后，图层名、柱表版式、板号习惯都可能不同。读图库要按“版式识别 → 分派”的结构写，并保留现有行列式柱表的路径。
9. **抽查不等于核对**。板区格判别目前只做了叠图抽查，没有逐格人工核对；柱旁说明的绑定没有实测。验收前要补。
10. **辅助调用的时延**。若共享机制要求在 30 s 的工具超时内同步完成，首次调用可能触发回退。结果正确但不完整，需要第二次调用才带上辅助值。应在 L2 提示里说明。

### 11.2 请负责人决定的问题

1. 是否同意把板的身份规则改为“有编号，或图纸说明给出默认板厚与标高”？无号板在界面上怎么称呼（建议“板区格”加轴间位置）？
2. LZ-36 与 KZ-36：工具只报冲突，是否同时自动生成一条审查问题？
3. 比例修正的范围：只在新工具里按证据定比例，还是同时修正现有梁对象、点选容差和视图变换（建议同时，单独立项并联合回归）？
4. 3D 中“建筑找坡标高”能否作为近似的柱顶或板面高度显示（带“近似”标记），还是一律不显示？
5. `extract.structure_schedule_row_extractor` 这个占位是保留、删除，还是并入 `extract.column_schedule_table`（建议并入后从宪章清单里去掉）？
6. 辅助提议放在哪里（Ground 的独立事实类型，还是单独的存储）？界面的参数卡是否显示辅助值（建议显示并标注“模型辅助，待确认”）？
7. 约 1000 条 `slab_panel` 是否全部写入 Ground（点选和证据需要），还是只在调用时计算、只落 `slab_field`？本设计按全部写入。
8. 墙边缘构件（YBZ）、悬挑板和雨篷是否列入下一期？
9. 3D 数据先走运行时暂存目录验证，还是直接并入编译流程？
10. 金样由哪位结构工程师签字确认？板区格的 140 格抽样核对由谁做？
11. 标高名称归并（A1）与 `extract.storey_elevation_system`、编译期标高体系是否合并为同一份提议（建议合并，由总架构统一）？
