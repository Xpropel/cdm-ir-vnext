# when_to_use
点选、框选或 3D 点选后解析规范化对象。2D 用 handle/bbox，点选上下文给了 drawing_id 就一并传入（锁定图纸，避免共享 handle 命中别的页）；3D 用 building_object_id。point 仅作消歧（必须伴随 handle/bbox/building_object_id），siblings 标 related。只读可同轮并行。source=ledger 的命中再调 view.object.card。preview 带 adopted_via=grid_intersection 的命中是经轴交点收编的已入账对象（点选的图元本身未绑定，按最近轴交点定位）：同样调 view.object.card 读参数卡。柱命中会附带 mark 匹配的 schedule_row related 命中（preview 带 linked_via=member_mark）：把其中的标高段 elevation_range、配筋 rebar_text 合并进回答，多段表行都要给。source=ground_fact 的命中（轴线、平法标注 pingfa_mark、标注组 annotation_group、索引气泡 index_link、表格行 schedule_row）没有参数卡：直接引用 preview 里的观测参数和 fact_ref 作答，并说明该对象尚未入账。轴线 preview 含 label（轴号）、family、orientation（vertical/horizontal）、direction、position + position_key（定位坐标，竖轴是 x、横轴是 y）、bbox、spacing（与同图同族相邻轴间距，mm）、drawing_id：用这些字段回答轴号/方向/位置/间距，不要再去调 view.object.card。

# do_not
不要单独用 point 当查询。不要把未命中编造成参数卡。不要写 fact_ref。不要因共享 handle 放弃 sibling。3D 命中也不要说「原始 CAD 图元」。不要对 source=ground_fact 的命中调用 view.object.card（object_revision_ref 为空），也不要把它说成已入账对象。
