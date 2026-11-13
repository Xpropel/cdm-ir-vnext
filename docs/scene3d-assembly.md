# 3D 组装：设计约定与验收（v1，2026-11-12；工作包 E 增补同日；工作包 G1、H3 增补 2026-11-13）

现状实测见 `.runtime/recon/scene3d_audit_report.md`：产品 3D 一件真构件都没有（编译期梁带因图纸单位未解出而全是假梁、整楼缩到 1/100、竖向体系为空），按下面的口径得 0。只用运行时已核对的数据拼出的原型（无梁）得 0.62。

## 1. 目标与打分（业主口径）

| 分值 | 内容 | 量法 |
|---|---|---|
| 0.2 | 每类构件识别完整 | 按类、按层对照图纸的覆盖率（加权，权重见第 4 节） |
| 0.4 | 构件间搭接：放进同一 3D 空间后的位置、标高、截面与交接 | 逐件平面/标高/截面误差在容差内的比例；结点合格率（柱顶接梁板、梁端落支承、板边落梁墙、墙底落筏板、柱底落基础）；浮空与同类重叠 |
| 0.3 | 整体协调 | 点选命中正确构件；信息卡（参数、来源图与句柄、核对状态、相关审查问题）完整；与二维图纸互跳；楼层/类别筛选；固定视角截图人工签字 |
| 0.1 | 运行负载与渲染效果 | 场景加载时间、帧率、内存；材质、边线、光照 |

“0.9”= 四块加权 ≥ 0.9，且柱、梁、板、墙的识别与搭接各自 ≥ 0.85。

## 2. 原则（硬约定）

1. **运行时组装**：3D 由运行时已核对的图纸事实组装（柱、板提取器，剪力墙工具，筏板与基础读取，梁读取，项目骨架与轴网）。不依赖编译期残缺数据，不改编译期正式产物；场景包沿用 3D_Shower 格式与网页查看器。
2. **统一平面坐标**：以轴网为唯一基准（毫米）。各平面视图到统一坐标的换算取项目骨架的逐视图配准，配不上的视图（残差超限、无带号轴线、比例读不出）不给构件定位，只按编号提供属性；不硬套。
3. **统一竖向**：标高表与基准取项目骨架；视图到标高段只经竖向体系（由骨架把图名、说明里写明的标高数字写入），不按标题猜楼层。
4. **构件参数卡**：每个构件一张卡，分类型与实例（字段见第 3 节）。构件 ID 由来源事实的 key 派生，场景构建只按 ID 等值连接。
5. **交接由代码按构造规则确定**，不交给模型；对不上的由质检报出缝隙或穿插，不猜着补齐。
6. **模型只在识图环节辅助**，沿用“三段式提示 + 整图数据包 + 代码核对”；未核对的只作线索，不进 3D 实体（可作为半透明提示层）。
7. **图纸没给相对位置的子结构单独成模**（2026-11-12 主控决定，例：33/33 厂廊自成一套无轴号小轴网，33 张结构图都没写它与主楼的相对位置）：按它自己的轴网和竖向体系组装成独立子模型，内部照常做交接，与主楼之间不做任何交接；场景里整体平移到主楼右侧、留出 10 m 间距显示，对象与分组都标“未定位：结构图未给出与主楼的相对位置”，平移量只作显示用偏移写明（`offset_basis: display_only`），不当作定位；质检对它单独计分，不计入主楼。
8. **已核对的标高别名按其轴线范围生效**：图名或柱表只写名称（“屋面”“楼梯屋面”）、标高表解不出的端点，取辅助任务 `structure.level_alias` 已存且代码核对通过的绑定，只作用于绑定写明的视图与轴线范围（端点 `basis = level_alias_verified`，证据带辅助记录与图元句柄）；没核对通过的保持未定，不借别处的值。
9. **示意端点不算按图准确**（业主 2026-11-12 决定，跨图补全设计 10.1 决定 4；工作包 G1）：图名端点只写名称、标高表和已核对别名都解不出，而该图自己的说明在构件所在分区写了建筑标高（如 29/33、30/33 “建筑找坡标高 26.200 / 31.600”）、另一张柱平面图的图名在同一分区写了同一数值、同一角色的结构标高（11/33 “主屋面至楼电梯屋面(标高26.20m)柱平面定位图”），且两边相交只有一个数值时，按这个数值“示意”画出：端点仍是 `unresolved`、不写 `value_m`，`bound_m` 写示意值，`basis = indicative:architectural_note_vs_column_plan_title`（由它定义的另一端 `basis` 以同一前缀开头、`bound_m` 随之推出），证据带说明与图名两处句柄；卡片 `params.indicative`、场景 `display.indicative` 写 `{label: "板图写的是建筑找坡标高，按柱图图名示意，待确认", basis, value_m, evidence: [{drawing_id, handles}]}`。审查侧照旧是待确认候选（不改）。按问题类型通用，不写死图号；不在 `cards.py` 增加状态。质检把示意构件计入完整性，不计入“按图准确”的标高合格；柱顶由示意构件托住的结点单列为“示意”。
10. **梯段平面示意**（工作包 H3）：结构图只有楼梯剖面、梯板详图、平台板详图和梯梁截面，没有楼梯平面，梯段宽、左右位置和梯井都没写（各层板图上楼梯间只画打叉方框）。梯段仍记 `flight_width_not_written`、`flight_side_unresolved`（未定，写明原因），平面按双跑楼梯示意：上行方向相反的两跑各占梯间一半（沿梯段方向上行的占横向坐标小的一半，反向的占另一半），不画梯井；卡片 `params.plan_indicative`、场景 `display.plan_indicative` 写 `{label, basis: "indicative:double_run_halves", side: lower|upper, width_mm, stairwell_across_mm, well_mm: null, well_status: "not_written", evidence}`。沿梯段方向（踏步数 × 踏步宽、端部平段、两端标高）按剖面准确。质检只查沿梯段方向的两端与“落在梯间横向范围内”。同一原则用于平台板厚：剖面没画板底线、旁边也没写平台编号的平台，同一剖面上写了平台板详图的平台板厚都相同时，按这个板厚示意画（板底仍 `unresolved`，`bound_m` = 顶 − 板厚，`basis = indicative:same_section_landing_detail`，证据为那些详图的句柄；`params.indicative` / `display.indicative` 写 `{label, basis: "same_section_landing_detail", value_m, thickness_mm, evidence}`，问题 `landing_thickness_indicative`）；详图板厚不一或没有详图的仍不画。首层梯段低端按剖面落在梯梁上、附近又没有该标高的平台或楼面的，梯梁没有平面位置，落点如实记“待定”（`stair_flight_end_on_unlocated_beam`）。
11. **组装问题只代表真问题**（工作包 H3）：卡片 `issues` 照旧全留；场景按问题代码分三类显示（`scene.ISSUE_KINDS`、`scene.issue_kind`）：
    - 构件问题（未列出的代码都是）：这一件对不上（缝隙、穿插、缺支承、浮空的断点等），进 `display.issues`，查看器画橙色点；
    - 图纸问题（`note_level_contradicts_title`、`level_indicative`、`flight_width_not_written`、`flight_side_unresolved`、`landing_thickness_indicative`、`stair_flight_end_on_unlocated_beam`）：同一张图、同一事实，所有构件共有的，按“代码 × 图”在场景顶层 `assembly_issues` 列一次（件数、构件 ID、至多 3 条不同说明），构件上只作诊断；
    - 诊断记录（`beam_top_unresolved`、`view_axis_labels_differ_from_frame`、`mark_not_written_on_flight`、`first/last_drawn_tread_on_landing_dropped`、`one_edge_drawn`、`end_gap_closed`、`span_count_not_written`、`landing_drawn_thickness_differs`、`section_drawn_enlarged`（柱按“截面注写、原位放大”画法画，轮廓是截面的等比放大，读取器已认出 `detail_scale_outline`；不等比的仍是构件问题 `section_vs_drawn_outline`）；另有两种按状态定：端点已由交接规则解出的 `level_unresolved`，以及浮空组里不是断点的 `floating`（`root: false`））：读取器或规则做了什么，进 `display.diagnostics`，不画点。

## 3. 构件参数卡（v1）

类型卡（按编号）：`type_id`、`family`、`mark`、`section`（柱 b×h 或异形顶点；墙厚；板厚；梁 b×h；筏板厚）、`material`（强度、抗渗）、`source`。

实例卡：

```text
component_id   来源事实 key 派生的稳定 ID
family         column | wall | wall_column | wall_beam | beam | slab | raft | footing | sump | foundation_beam | stair | post_pour_strip
mark / type_id 编号与类型
plan           统一坐标里的平面几何（point+轮廓 / 中线段+宽 / 多边形），单位 mm；anchor = 最近带号轴交点+偏移
vertical       bottom / top：先写符号式（level:基础顶面、elevation:-3.100、level:+4.150、offset_mm），再解算出 value_m；解不出的标 unresolved，不假定
relations      supported_by / frames_into / hosted_by / part_of（指向 component_id）
source         drawing_ids、handles、facts、tool、verification（rule | model_verified | model_cross_sheet | lead）
issues         解算或交接中发现的问题（缺标高、配准失败、与相邻构件不交接等）
```

## 4. 质检（qa3d）

脚本：`cadh_eval/harness/qa3d.py`（由 `cadh_eval/experiments/scene3d_audit/tools/qa3d.py` 收编），一次约 1 分钟，同时出数字与固定视角截图（俯视、四立面、两个等轴测、每层）。

- 容差：平面 50 mm、标高 20 mm、截面 10 mm、结点 50 mm。
- 类别权重：梁 0.25、板 0.25、柱 0.20、墙 0.10、墙柱 0.05、楼梯 0.05、筏板 0.04、独基 0.04、集水坑 0.01、基础梁 0.01。
- 图纸真值：每类的应有数量与逐件位置、截面、标高（见摸底报告第 2 节），随工作包补齐。文件 `cadh_eval/rubric/scene3d_truth.json`，由 `cadh_eval/harness/qa3d_truth.py` 生成：柱、墙、墙柱、筏板的平面取读取器按图上轴号量出的“轴号 + 偏移”，板取图面轮廓经骨架逐视图配准（读取器自带的 `grid_mm` 在分块绘制的 29/33、30/33 上整块错位，只作交叉核对）；截面取编号表与说明；标高取图名、说明写明的数字（同名借用另标），图上没写数值的端点记为未定。梁、独基、集水坑、基础梁、楼梯目前只有应有数量，逐件真值由 B、C 包补。
- 用法：`qa3d.py --package <3D_Shower> --scope project --out qa.json --md qa.md [--viewer <工作目录>]`；`--viewer` 用无头 Chrome 量加载时间、帧时间、JS 堆，做真实鼠标点选并读回信息卡，试二维互跳与筛选，同时出固定视角截图（俯视、南立面、东立面、两个等轴、每层、指定图）。`qa3d.py --selftest` 跑规则自检。
- 四块的量法：场景对象按类别、平面距离、顶标高与真值一对一匹配。完整性 = 按类加权的匹配覆盖率；搭接 = 0.5 × 按类加权的逐件合格率（平面、标高、截面都在容差内；图上未定的端点，场景也标未定才算合格）+ 0.3 × 五类结点合格率的平均（没有可查对象的结点类记 0）+ 0.2 ×（1 − 浮空比例）×（1 − 同类重叠比例）；协调 = 点选命中、信息卡完整、二维互跳、楼层/类别筛选、截图签字五项平均；负载 = 0.5 × 加载/帧时间/内存 + 0.5 × 材质边线光照。人工签字的部分在总分里记 0，另报“只计已测部分”。只认匹配上真值的对象：假构件不得分。
- 查看器部分（G1 起）：`--viewer` 跑 `harness/qa3d_viewer.mjs`，读它的 `viewer.json`（`cadh.qa3d_viewer/2`）。点选命中 = `blocks.coordination.parts` 的 `pick_hit` 与 `pick_geometry_truth` 的平均；信息卡 = 命中点选的四个 `card.parts`（参数、来源图与句柄、核对状态、审查问题），场景带 `review_findings` 列表时，包没给它挂意见的构件，审查问题一项算齐，挂了的要卡片显示出来；场景没有这个列表（没接意见）时，卡片上要有意见才算；二维互跳 = `jump_2d.rate`；楼层/类别筛选 = `storey_filter` 与 `category_filter` 两项检查的平均；加载、帧时间、JS 堆取 `blocks.performance`（帧时间取“按原样显示”的中位数，没有时取 1000 / 环绕帧率）；材质边线光照按画法记：WebGL（硬件或软件）有分色材质、光照和边线通道记 1，Canvas 2D 退路只有平涂加轮廓记 0.5。经旧查看器钩子测的，旧查看器没有的项记 0。没跑查看器时，信息卡与筛选按场景数据算（`display.layer_group` 也算类别分组），点选、互跳、负载记 0。
- 示意构件（第 2 节原则 9）：计入完整性；逐件检查里它的示意端点一律不算标高合格（`indicative: true`），即便真值也记未定；示意梁的梁端、示意板的板边、只由示意构件托住的柱顶，单列“示意”（`junctions.*.indicative`），不进结点合格率。
- 结点口径（工作包 H3，自检 `qa3d_selftest.py` 的 `h3` 一组）：
  - 柱顶在视图分段处、同位置向上还接着另一段柱（上柱底 = 本柱顶，50 mm 内，平面重叠）的算“连续”，合格，不要求梁板（`junctions.column_top_vs_beam_slab.continuous` 计数）；
  - 柱底：立在梁上的柱（梁顶 = 柱底，柱轮廓与梁 50 mm 内相接，梁画到柱面为止）合格；
  - 梁端：端部只碰到立在本梁顶上的竖向构件（它是荷载，不是支座）时是“梁上柱节点”：同一构件下另有同顶标高的梁相接即合格（支承链里节点随相接梁的另一端落地），没有就不合格；
  - 板边：梁、墙的高度跨过板顶（如高出板面的边梁）也算承托；没有梁墙时，沿竖向构件侧面（柱边缺口、贴墙）且不长于该面的边算承托；
  - 楼梯梯段平面（第 2 节原则 10）：真值 `plan.across_mm` 给梯间横向范围，查沿梯段方向两端（50 mm）与两端是否落在横向范围内；
  - 所有距离比较带 0.5 mm 浮点余量（与组装规则同）。
  这些口径改变前后的分数并列报告（`cadh_eval/experiments/scene3d_h3/tools/harness_before/` 是改前的 qa3d 与真值）。

## 5. 工作包

| 包 | 内容 | 依赖 |
|---|---|---|
| A 组装底座 | 构件参数卡注册表；统一坐标与竖向；柱、板、墙、墙柱、筏板入卡；交接 v1（柱底顶到标高、板到楼面、墙到筏板）；场景由 view.render.scene 提供；qa3d 收编并按第 1 节出四块得分 | — |
| B 梁 | 单位正确的梁几何读取（梁边线、支座间跨、与平法编号和截面关联、梁顶与标高差），输出实例卡 | 卡片字段（第 3 节） |
| C 基础与细部 | 独立基础、集水坑、基础梁，解出“基础顶面”；楼梯、后浇带；33/33 自有轴网 | A |
| D 查看器 | 点选与信息卡、二维互跳、楼层/类别筛选、剖切、审查问题在 3D 上标注、材质光照、性能（实例化、合并几何） | 场景包格式 |
| E 交接 v2 | 梁端到柱面或墙面、梁顶与板顶、板边、柱跨层连续、墙柱并入墙、柱底落基础 | A、B |
| H3 准确度与细节 | 梁上柱与梁上柱节点、柱顶连续、板边落高边梁与构件侧面、浮空断点；楼梯平台板厚、端部平段、梯段示意半宽；基础梁过柱；洞口上的后浇带；组装问题分三类 | E、G1 |

## 6. 组装上下文（ctx）与来源接口（工作包 A 落地）

代码在 `cdm_ir/scene3d/`。每个来源是 `cdm_ir/scene3d/sources/<family>.py`，提供 `cards(ctx) -> list[dict]`；注册表（`registry.SOURCES`：columns、slabs、walls、wall_columns、raft、beams）按序调用，把 dict 校验成内部卡片（`cards.card_from_dict`），不合约定的卡记为 `card_rejected` 问题、不画。`beams` 是梁的接入点：没有 `beams.py` 时跳过（`sources` 里记 `missing`），放进来即生效（模块内容哈希进场景输入哈希，自动重建）。

### 6.1 ctx 提供什么（`context.AssemblyContext`）

| 类别 | 接口 | 说明 |
|---|---|---|
| 运行时图纸数据 | `ctx.port`、`ctx.sheet(drawing)`、`ctx.sheet_pack(drawing)`、`ctx.formal_number(drawing)` | 编译产物的图元（只读），整图数据包（`origin` 图框左下角、`mm_per_unit` 证实比例：包内毫米 = (图纸坐标 − origin) × 比例） |
| 逐视图配准 | `ctx.locate(drawing, view_key, x, y)`、`ctx.locate_ring(drawing, view_key, points)`、`ctx.anchor(x_mm, y_mm)`、`ctx.axis_mm(label, "x"/"y")`、`ctx.frame_id` | 经该视图在骨架里的 patch 换算到统一坐标（毫米）；一组点必须落在同一 patch。`view_key` 对不上时按点所在视图找（`basis=view_region`）。未配准、自有轴网、其它坐标系、跨断开线的点抛 `Unplaced(code)`（`view_unregistered`、`view_own_frame`/`view_other_frame`、`spans_patches`、`outside_patches`），来源把它写进卡片 `issues`、`plan` 置空，不硬套 |
| 竖向体系 | `ctx.vertical`（`VerticalSystem`）：`view_end(drawing, view_key, "at"/"lower"/"upper")`、`by_name(name)`、`elevation(value, basis)`、`is_foundation(end)`、`floor_levels()`、`lowest_floor_m()`、`storeys()`、`storeys_of(low, high, thin=)`、`datum` | 只取骨架写进标高表的值：图名写明的数字、同名借值（R3）；解不出的端点 `unresolved`。楼层 = 主框架结构楼面/屋面标高切分，最下加一层基础层（`storey:el-3.100` 这类 ID） |
| 提取器入口 | `ctx.columns()`、`ctx.slabs()`、`ctx.member_rows(task_id)` | 柱、板提取器的 build（与工具同一 memo 键，key 与 Ground 事实一致）；助手任务的已存行（只读已存提议，不触发模型） |
| 共享与问题 | `ctx.shared`、`ctx.issue(code, detail, **extra)` | 来源间共享的读取结果（墙与墙柱共用一次墙读取）；不属于某张卡的问题（如“未核对墙线索 N 条不进实体”） |

测试可经构造参数 `columns_entry`、`slabs_entry`、`rows_entry`、`pack_entry`、`sheet_entry` 喂合成数据。

### 6.2 卡片 dict（来源返回）

类型卡：`{"card": "type", "type_id", "family", "mark", "section", "material", "source"}`。

实例卡：`{"card": "instance", "component_id", "family", "mark", "type_id", "plan", "vertical", "relations", "source", "issues", "params"}`。

- `component_id = cards.component_id(family, 来源 key)`（`cmp:<family>:<sha256 前 20 位>`）；柱、板、筏板的来源 key 是 Ground 事实 key，墙与墙柱是 `assist:<task>:<图>:<类>:<句柄>`。
- `plan`：`{"kind": "point", "frame_id", "point_mm", "outline_mm"}` / `{"kind": "axis", "start_mm", "end_mm", "width_mm"}` / `{"kind": "polygon", "points_mm", "holes_mm"}`，另带 `anchor`（`ctx.anchor` 给）。
- `vertical.bottom/top`：`{"symbol", "status": "resolved"|"unresolved", "value_m", "offset_mm", "basis", "level_id", "bound_m", "evidence"}`。`resolved` 必须有 `value_m`；`unresolved` 不许有 `value_m`；`bound_m` 只给未解端点，表示图上写明、构件必定到达的标高（如“基础顶面至 7.750”柱段下端的 bound 为最低楼面 −0.050），或第 2 节第 9 条的示意值（`basis` 以 `indicative:` 开头），场景画到 bound 并标 `degraded`。
- `source.verification`：`rule | model_verified | model_cross_sheet`；`lead` 直接拒收（线索不进实体）。跨图核对过的同一构件记在 `source.corroborated_by`，不另起实体。
- `params`：实例级的读数（实测截面、板厚依据、图上轴号偏移等），原样进信息卡。

梁（工作包 B）照此返回 `family: "beam"` 的卡：`plan` 用 `axis`（梁中线 + 梁宽），`vertical` 顶用板面/梁顶标高符号、底用 `offset_mm = −梁高`；交接 v1 不处理梁，交接 v2 再加。

**读取器式来源的转换（工作包 E，`sources/_convert.py`）。** 梁（B）和基础类（C：独立基础、集水坑、基础梁、楼梯、后浇带）的读取器按自己的写法出卡（`plan.kind = centerline | polygon | point` 带 `status/reason`，竖向端点带 `symbolic`，relations 是带支座类型的字典，另有 `span/section_mm/status` 等键，类型卡单列）。来源的 `cards(ctx)` 统一写成：

```python
from ._convert import convert, is_assembly_context, reader_context

def cards(ctx):
    if is_assembly_context(ctx):
        built = ctx.memo("<family>.read", lambda: read(reader_context(ctx)))   # 一次组装只读一次
    else:
        built = read(ctx)                                                      # 读取器自己的 ctx 照旧
    return convert(built.instances, built.types, ctx, external=None)
```

`convert(instances, types, ctx, *, external=None)` 先出类型卡再出实例卡，全部能过 `card_from_dict`：
- ID：`component_id(family, 读取器 id)`、`type_id(family, mark, 读取器类型 id)`；读取器 id 留在 `params.reader_id`（`reader_ids(cards)` 反查），`external` 给别的来源已出卡的 读取器 id → component_id（如基础梁底端指向独立基础顶）。
- 平面：已定位的 `centerline` → `axis`（宽取 `width_mm`，其次 `section_mm[0]`，都没有按图上宽度画并记 `section_missing`）、`polygon` → `polygon`（`top_outline_mm` 进 params）、`point` → `point`；未定位的 `plan = None`，记 `plan_<code>`（`view_other_frame`、`view_<status>`、`outside_patches`、`spans_patches`、`unresolved`），不画；视图在独立子模型（第 2 节第 7 条）的，用 `drawing_units` 经 `ctx.locate_ring` 重新定位到子模型坐标。
- 竖向：`level:+4.150`/`abs:`/`elevation:` → `elevation:4.150`（`offset_mm` 照留，`abs` 的偏移归零）；名称 → `level:<名>`；`top-h` → `ref:<本件>.top`、`bottom+h` → `ref:<本件>.bottom`；`<读取器 id>.top` → `ref:<component_id>.top`。图名端点标高表解不出时取已核对别名（第 2 节第 8 条）；由另一端加偏移定义的端点随之解出。没有别名而能示意的（第 2 节第 9 条，`VerticalSystem.view_indicative`）只写 `bound_m`，另一端的 `bound_m` 随之推出，`params.indicative` 写明。未解端点不带值、可带 `bound_m`。
- relations 只放 component_id；读取器的支座声明（端、类型、句柄、指向）进 `params.supports`，`supported_by` 由交接 v2 按几何填。

### 6.3a 竖向别名与独立子模型（工作包 E）

- `ctx.aliases()`：`member_rows("structure.level_alias")`（只读已存提议，不调模型）→ `AliasBinding`（`unit` title_block/schedule_row、名称、值、`level_id`、`frame_id`、范围框 `box_mm`（`zone_id` 的框或 `axis_from/axis_to` 的条带，边界放宽 500 mm）、视图、`elevation_kind`、证据）。`VerticalSystem(skeleton, frame_id, aliases)`：`view_end(drawing, view_key, which, at_mm=None)` 在标高表解不出时取该视图、同名、范围内唯一值的别名；`by_name(name, at_mm)`/`name_alias` 用柱表类绑定。多值冲突或范围外 → 仍未定。
- 别名只来自叠加层给出的有效记录：A1 的逐项指纹只含该项所在坐标系的标高、分区、陈述和视图（不含整份骨架指纹），读取器升版而这些输入不变时旧记录仍有效；输入变了的项失效，后台的任务 basis 含各项期望指纹，所以同时判该单元“新”，预热会重问（提示词未变时 LLM 缓存命中，不发真实请求）。
- `ctx.vertical_for(frame_id)`：每个坐标系一个竖向体系（`ctx.vertical` 即主框架的）。`ctx.detached()`：没有任何图把它放进主框架的、有已配准平面视图的坐标系 → 显示偏移（主框架最右轴 + 10 m，依次向上排）；`ctx.locate_ring` 对这些坐标系的视图照常换算到子模型坐标。

### 6.3b 交接 v2（工作包 E，`junctions.apply(cards, vertical, *, verticals=None, foundation_top=None, version=2)`）

按坐标系分组，每组先跑 v1 再跑下列规则（容差：平面 50 mm，标高 20 mm）；子模型之间、子模型与主楼之间不做交接，`foundation_top` 只用于主框架：
1. 柱底：同位置下柱顶 = 本柱底 → `supported_by` 下柱（截面变化写进记录）；柱在筏板内且底为“基础顶面” → 底 = `ref:<筏板>.top`；在筏板外 → 问 `foundation_top(x_mm, y_mm)`（C 包提供，返回 `{"status": "resolved", "value_m", "component_id"(读取器 id 或 component_id), "basis", "evidence"}` 或 None），有值 → 底 = `ref:<基础>.top`（或 `elevation:`）、`supported_by` 基础，无值 → 记 `foundation_top_pending`；其余立在同标高的墙、梁上，否则报缝隙/穿插或无支承。
2. 柱顶：顶标高 50 mm 内有接触的梁、板（或筏板）；没有的记 `column_top_free`，同位置上柱底不接的报缝隙/穿插。按图准确的梁板优先；只由示意构件（第 2 节第 9 条）托住的，记录带 `indicative: true`、说明写“（示意）”。
3. 梁端：每跨两端到柱面、墙面、墙柱或主梁边（端点到支承轮廓的距离 ≤ 50 mm，竖向有重叠），优先读取器声明的支座类型与句柄 → `supported_by`；伸进支承 > 50 mm 记穿插，离开 > 50 mm 记缝隙；`XL` 悬挑梁的自由端不查。
4. 梁顶与板顶：两侧有板的梁，梁顶须等于其中一块板顶（无标高差注写即楼面板顶，有注写按注写），不等的报出、不改。
5. 板边：每条 ≥ 300 mm 的边中点在某梁/墙中线的半宽 + 50 mm 内且顶标高相等 → `supported_by`；落不上的边报出。
6. 墙柱 `part_of` 所在的墙（v1）。墙与墙柱的底（工作包 G1，总监裁定）：与柱同一规则——底为“基础顶面”的墙、墙柱先问 `foundation_top`（墙柱取中心一点，墙取中线 10%/30%/50%/70%/90% 五点，五点须落在同一个顶面上），有值 → 底 = 其下基础构件顶面（`ref:<基础>.top`，`basis = junction_on_foundation_top:<依据>`，`supported_by` 该构件，记录 `wall_bottom_on_support` / `wall_column_bottom_on_support`）；例：④ C/D/E 的墙柱落 JL2 顶 −2.0，不再穿入 JL2。五点顶面不一或没有钩子 → 仍按 v1 筏板规则，不一的记 `foundation_top_varies`。
7. 支承链：从筏板、独立基础、集水坑、基础梁往上推（柱经其支承，墙与墙柱经底部或所属墙，梁两端都要落在已落地构件上，板一半以上的边），推不到的记 `floating`；同类构件平面重叠 > 较小者 25% 且竖向重叠 > 50 mm 的记 `overlap_same_family`。

工作包 H3 的增补（通用，适用于任一类“站在梁上的竖向构件”：柱、墙柱、墙）：

1a. 柱底、墙底：底已解且等于某梁顶，构件轮廓与梁重叠或在 50 mm 内（梁跨画到构件面为止，梁在构件下面连续）→ `supported_by` 这些梁，记录说明“立在梁上（N 根梁：编号，梁顶 = 底）”。例：+22.5 起的 LZ-36。
2a. 柱顶在视图分段处、同位置上柱底 = 本柱顶（20 mm 内）→ `column_top_capped` 合格，记录带 `continuous: true`，说明“柱顶在视图分段处，上接 …（连续）”，不记 `column_top_free`。
3a. 梁端：立在本梁顶上的竖向构件（底 ≥ 梁顶 − 20 mm）不算这根梁的支座。端部落在这样的构件下（50 mm 内）是梁上柱节点：同一构件下另有同顶标高的梁相接 → 合格，`support = "joint"`，记录带 `joint`（该构件）与 `partners`（相接的梁），`frames_into` 这些梁；没有 → `beam_end_unsupported`（“端部在 … 下，没有其它梁相接”）。
5a. 板边：梁、墙的高度跨过板顶（底 < 板顶 − 50 mm ≤ 顶，如高出板面的边梁）也承托；没有梁墙的边，沿竖向构件侧面（中点到轮廓 ≤ 50 mm，边长不超过轮廓沿该方向的长度加两端容差）的也承托（柱边缺口、贴墙）。
7a. 支承链：节点在它的任一根梁其余各端都已落地时落地，组内各梁随之落地。浮空构件按 relations 连成组，`floating` 问题带 `root`：没有任何支承关系的构件是断点；组内都没有报缺支承（`SUPPORT_ISSUES`）时，组内最低的构件也是断点（说明写“同组 N 件浮空，这里是组内最低处”）；其余 `root: false`，只作诊断。
- 比较带 0.5 mm 浮点余量（`GEOMETRY_EPS_MM`，配准换算的误差，如 50.03 mm）。
- 基础梁过柱（C 包读取器把一条基础梁在柱面断成跨）：同一条梁相邻两跨在同一根柱处断开（两跨支座同为该柱的句柄），补一张“节点”卡画柱下这一段（`params.part = "joint"`、`joint_of` 两跨、`joint_column_handles`），例：JL2 在 ④/D 柱下的 0.5 m 空档。
- 后浇带：带有一半以上落在本图板读取判为洞口的区域内（`h=0` 等），该层此处没有板，不画（`plan = None`，`plan_strip_over_opening` 写洞口编号与依据，进“未展示记录”）。
- 楼梯（`sources/stairs.py` v3，读取器 `stair_section/2`）：剖面尺寸链在梯段第一级（最后一级）踢面处接出的、短于三级踏步的一段为端部平段（`flat_low_mm` / `flat_high_mm`，例：TB2 低端 540），梯段沿长随之加长；剖面上离梯段端 1.5 m 内的 `TL…` 记为该端梯梁（`end_beams`，梯梁只有剖面与截面，没有平面位置，不建模）；平台按剖面上离它最近、不属于梯段的 `TB…` 编号取平台板详图（详图中竖写的一个板厚、横写的一个长度）的板厚（`thickness_basis = written_detail`），剖面画厚不同的记 `landing_drawn_thickness_differs`；有编号而没有详图、又没画板底线的平台板厚未定，报 `landing_mark_without_detail`，画不出（`left_out` 里 `vertical_unresolved`），落在它上面的梯段端仍以它为支承，并在梯段上报 `stair_flight_end_on_undrawn_landing`（构件问题，说明平台为什么没画）。没有编号、没画板底线的平台：同一剖面各平台板详图板厚一致时按原则 10 示意画（`landing_thickness_indicative`，图纸问题），否则报 `landing_thickness_not_drawn`、不画。
- 梯段端（规则 12 增补）：没有同标高平台或楼面可落、剖面在这一端写了梯梁的，记 `stair_flight_end_on_unlocated_beam`（图纸问题：楼梯平面缺失，梯梁位置未定；记录 `support = "stair_beam_unlocated"`、`beam`；它也列在 `SUPPORT_ISSUES` 里：所在浮空组的断点已由它说明，不再另取组内最低处）；附近有同标高楼面只是没接上的，仍是构件问题 `stair_flight_end_unsupported`，说明里写出该端梯梁。

`assemble(..., foundation_top=None, junction_version=2)`：不传时用 `foundation_top_hook(ctx)` 试取 `cdm_ir.scene3d.sources.foundations.foundation_top(ctx)`（C 包合并后生效，失败记 `foundation_top_failed`）；传进去的 `ctx` 就是 `AssemblyContext`，读取器式来源要的 `sheet_port`、`skeleton`、`frame_id` 都在。

### 6.3 交接 v1（`junctions.py`）

柱端对标高表；板面在楼面标高（板自身说明另有标高的除外）；墙、墙柱底端未解且落在筏板轮廓内（50 mm 内）→ 底 = `ref:<筏板>.top`、`supported_by` 筏板；底端已解但与筏板顶差 > 20 mm → 记缝隙/穿插问题，不改；墙柱碰到的墙身记 `part_of`。只作用于已定位的卡。

### 6.4 场景包与服务

- 每张已定位、竖向可画的实例卡一个场景对象，`scene_object_id = solid_id = building_object_id = component_id`；几何单位米。`solid_type`：柱、墙柱 `column`，墙 `wall_leaf`，板 `slab`，筏板 `raft`（查看器“其它”层），梁 `beam`。`display` 带 family、编号、截面、材料、params、符号式与解算后的竖向、来源图号与句柄、核对状态、relations、issues、`review_findings`（G1 起按下文规则挂上）。
- 分片：`project`、`discipline:structure`、`storey:*` 及组合；整楼与结构范围首屏画整楼分片（manifest `shard_index.first_paint`）。包内另有 `scene3d_cards.json`（全部卡片、交接记录、未入场景原因、竖向体系）和 `input_stamp.json`（输入哈希）。
- 整楼与结构范围的分片把没画进场景的卡按类别、原因汇成查看器的“未展示记录”（`omissions`，`reason` 为 `<family>:plan_unplaced` 或 `<family>:vertical_unresolved`，`detail` 写件数、图号、原因和编号），分片 `complete=false`；楼层分片不带这些记录。
- 工作包 E 的增补（只加不改）：独立子模型的对象 `display.label` 前加“[未定位] ”，`display.placement = {status: "unlocated", frame_id, note, display_offset_mm, offset_basis: "display_only"}`，`candidate_group_ids` 加 `group:detached:<frame>`，`geometry` 的 `frame_id` 是子模型坐标系、`plan_source` 取新值 `"frame_mm/1000+display_offset"`，另加 `display_offset_m`、`placement: "unlocated"`（坐标已含偏移）；未展示记录加一条 `reason = frame:detached`；`scene3d_cards.json` 加 `detached_frames`（每个子模型的偏移、说明、卡数、对象数、竖向体系）与 `vertical.aliases`；输入哈希加 `level_alias` 已存行摘要。
- 工作包 G1 的增补（只加不改）：
  - `display.indicative`（第 2 节第 9 条）；示意端点的 `display.vertical.<端>` 另加 `indicative: true`，`note` 写“示意：按柱图图名画到 …（板图写的是建筑找坡标高，待确认）”。
  - `display.layer_group`：独基、集水坑、基础梁 `"基础"`，楼梯 `"楼梯"`，后浇带 `"后浇带"`；其它类别不设。
  - 审查问题（`findings.py`）：读项目 `review/findings.jsonl` 与 `review/archive/findings-*.jsonl`，每条取最新修订；在写场景包时挂到构件，规则不猜：问题的某条证据与构件同图（构件的 `source.drawing_ids` 或 `corroborated_by` 的图），且（问题的标题、理由、标签、建议或该条证据说明里按整词写了构件编号——编号须含字母和数字，`KL1` 不匹配 `KL10`；或该条证据的标注框与构件在该图的来源图元框重叠）。每个分片的 `scene.json` / `scene.data.js` 顶层加 `review_findings = [{finding_id, title, severity, status, drawing_id, component_ids, evidence: [{drawing_id, handles}], archived, matched_by}]`（挂不上的 `component_ids` 为空、只带图号；撤回的照列并带 `status`，由查看器区分），场景 ID 与内容哈希仍只取对象；挂上的构件 `display.review_findings` 列 `{finding_id, title, severity, status, drawing_id, archived}`。项目目录取渲染目标 `<项目>/artifacts/render3d/<名>` 的 `artifacts` 上一级（`RuntimeSceneService(findings_root=)` 可改）；包的输入哈希加审查问题摘要（`+review:<摘要>`），组装缓存不受影响。
- 工作包 H3 的增补（只加不改）：
  - `display.diagnostics`：诊断与图纸问题（第 2 节原则 11），格式同 `display.issues`（`"<code>: <说明>"`）；`display.issues` 只留构件问题。读取器只给代码、不带说明的问题（如 `mark_detail_steps_differ`、`drawn_width_differs_from_section`、`flight_width_not_written`），说明取 `scene.ISSUE_TEXT` 的中文；表里没有的代码仍以代码作说明。
  - 每个分片的 `scene.json` / `scene.data.js` 顶层加 `assembly_issues = [{kind: "drawing", code, drawing_id, formal_number, details, component_ids, count, detail, count_in_scene} | {kind: "assembly", code, detail, drawing_id, count}]`：图纸问题按“代码 × 图”一条（分片只留有构件在内的条目，`component_ids` 截到分片内，`count_in_scene` 为分片内件数），`assembly` 为组装本身的问题；`scene3d_cards.json` 加同名全量列表，`summary.issues_by_kind`（三类各代码的条数），`summary.families.*.with_member_issues`。
  - `display.plan_indicative`（第 2 节原则 10），含 `well_mm: null`、`well_status: "not_written"`（梯井宽图上没写）。
  - 示意平台（原则 10）：`display.indicative` 的 `basis = "same_section_landing_detail"`、另带 `thickness_mm`；板底 `display.vertical.bottom` 带 `drawn_to_m`、`indicative: true`，`note` 写“板底未定；示意：按同一剖面平台板详图的板厚画到 …（…待确认）”。查看器按已有的 `display.indicative` 显示为示意，不需改。
  - 交接记录：`continuous`（柱顶连续）、`support: "joint"` 与 `joint`、`partners`（梁上柱节点）；`support: "stair_beam_unlocated"` 与 `beam`（梯段端落在没有平面位置的梯梁上）；`floating` 问题加 `root`。
  - 楼梯卡 `params`：`plan_indicative`、`end_beams: {low, high}`、`section_mm.flat_low` / `flat_high`（mm）；平台 `mark`、`section_mm.thickness_basis`（`written_detail` | `drawn`）、`section_mm.drawn_thickness`、`source.detail`（平台板详图：视图、编号、板厚、长度、句柄）、`source.handles.mark/detail`；梯段 `source.handles.flat_dimensions`。场景几何：梯段端部平段是 `representations` 里 `role: "stair_flat"` 的一块（该端标高，厚一级踢面），`stair_flight.flat_low_m` / `flat_high_m`，`geometry.axis` 为踏步段，`stair_flight.low_end` / `high_end` 仍是整块梯板的两端。
  - 基础梁节点卡 `params.part = "joint"`、`joint_of`、`joint_column_handles`；未展示记录新原因 `post_pour_strip:plan_unplaced`（`plan_strip_over_opening`）。
- `view.render.scene` 先问 `service.RuntimeSceneService`：输入哈希（本包代码、来源模块、提取器与骨架的图纸令牌、已存墙识别行）命中且清单有该范围 → `completed`（`cache_reuse`）；否则后台组装，等待 15 秒内完成 → `completed`，否则 `queued`（同一范围再取即得）。无编译图纸、组装为空或 `CDM_IR_SCENE3D=0` 时回到原编译期路径。不写编译期正式产物。
