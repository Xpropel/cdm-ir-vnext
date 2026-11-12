# 3D 组装：设计约定与验收（v1，2026-11-12）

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
- 用法：`qa3d.py --package <3D_Shower> --scope project --out qa.json --md qa.md [--viewer <工作目录>]`；`--viewer` 用无头 Chrome 量加载时间、帧时间、JS 堆，做真实鼠标点选并读回信息卡标题，同时出固定视角截图（俯视、南立面、东立面、两个等轴、每层、指定图）。`qa3d.py --selftest` 跑规则自检。
- 四块的量法：场景对象按类别、平面距离、顶标高与真值一对一匹配。完整性 = 按类加权的匹配覆盖率；搭接 = 0.5 × 按类加权的逐件合格率（平面、标高、截面都在容差内；图上未定的端点，场景也标未定才算合格）+ 0.3 × 五类结点合格率的平均（没有可查对象的结点类记 0）+ 0.2 ×（1 − 浮空比例）×（1 − 同类重叠比例）；协调 = 点选命中、信息卡完整、二维互跳、楼层/类别筛选、截图签字五项平均；负载 = 0.5 × 加载/帧时间/内存 + 0.5 × 材质边线光照。查看器包与人工签字的部分在总分里记 0，另报“只计已测部分”。只认匹配上真值的对象：假构件不得分。

## 5. 工作包

| 包 | 内容 | 依赖 |
|---|---|---|
| A 组装底座 | 构件参数卡注册表；统一坐标与竖向；柱、板、墙、墙柱、筏板入卡；交接 v1（柱底顶到标高、板到楼面、墙到筏板）；场景由 view.render.scene 提供；qa3d 收编并按第 1 节出四块得分 | — |
| B 梁 | 单位正确的梁几何读取（梁边线、支座间跨、与平法编号和截面关联、梁顶与标高差），输出实例卡 | 卡片字段（第 3 节） |
| C 基础与细部 | 独立基础、集水坑、基础梁，解出“基础顶面”；楼梯、后浇带；33/33 自有轴网 | A |
| D 查看器 | 点选与信息卡、二维互跳、楼层/类别筛选、剖切、审查问题在 3D 上标注、材质光照、性能（实例化、合并几何） | 场景包格式 |
| E 交接 v2 | 梁端到柱面或墙面、梁顶与板顶、板边、柱跨层连续、墙柱并入墙、柱底落基础 | A、B |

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
- `vertical.bottom/top`：`{"symbol", "status": "resolved"|"unresolved", "value_m", "offset_mm", "basis", "level_id", "bound_m", "evidence"}`。`resolved` 必须有 `value_m`；`unresolved` 不许有 `value_m`；`bound_m` 只给未解端点，表示图上写明、构件必定到达的标高（如“基础顶面至 7.750”柱段下端的 bound 为最低楼面 −0.050），场景画到 bound 并标 `degraded`。
- `source.verification`：`rule | model_verified | model_cross_sheet`；`lead` 直接拒收（线索不进实体）。跨图核对过的同一构件记在 `source.corroborated_by`，不另起实体。
- `params`：实例级的读数（实测截面、板厚依据、图上轴号偏移等），原样进信息卡。

梁（工作包 B）照此返回 `family: "beam"` 的卡：`plan` 用 `axis`（梁中线 + 梁宽），`vertical` 顶用板面/梁顶标高符号、底用 `offset_mm = −梁高`；交接 v1 不处理梁，交接 v2 再加。

### 6.3 交接 v1（`junctions.py`）

柱端对标高表；板面在楼面标高（板自身说明另有标高的除外）；墙、墙柱底端未解且落在筏板轮廓内（50 mm 内）→ 底 = `ref:<筏板>.top`、`supported_by` 筏板；底端已解但与筏板顶差 > 20 mm → 记缝隙/穿插问题，不改；墙柱碰到的墙身记 `part_of`。只作用于已定位的卡。

### 6.4 场景包与服务

- 每张已定位、竖向可画的实例卡一个场景对象，`scene_object_id = solid_id = building_object_id = component_id`；几何单位米。`solid_type`：柱、墙柱 `column`，墙 `wall_leaf`，板 `slab`，筏板 `raft`（查看器“其它”层），梁 `beam`。`display` 带 family、编号、截面、材料、params、符号式与解算后的竖向、来源图号与句柄、核对状态、relations、issues、`review_findings`（待接）。
- 分片：`project`、`discipline:structure`、`storey:*` 及组合；整楼与结构范围首屏画整楼分片（manifest `shard_index.first_paint`）。包内另有 `scene3d_cards.json`（全部卡片、交接记录、未入场景原因、竖向体系）和 `input_stamp.json`（输入哈希）。
- 整楼与结构范围的分片把没画进场景的卡按类别、原因汇成查看器的“未展示记录”（`omissions`，`reason` 为 `<family>:plan_unplaced` 或 `<family>:vertical_unresolved`，`detail` 写件数、图号、原因和编号），分片 `complete=false`；楼层分片不带这些记录。
- `view.render.scene` 先问 `service.RuntimeSceneService`：输入哈希（本包代码、来源模块、提取器与骨架的图纸令牌、已存墙识别行）命中且清单有该范围 → `completed`（`cache_reuse`）；否则后台组装，等待 15 秒内完成 → `completed`，否则 `queued`（同一范围再取即得）。无编译图纸、组装为空或 `CDM_IR_SCENE3D=0` 时回到原编译期路径。不写编译期正式产物。
