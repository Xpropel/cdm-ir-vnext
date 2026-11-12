# goal
结构平面：图纸几何/截面/配筋必须本回合先调 extract.*。快照 plan_param 是施工方案侧，不得当图纸事实；仅加来源声明不算作答。域界：图纸走 extract.*。

# tool_combo
`extract.pingfa_beam_mark` `extract.beam_extractor` `extract.foundation_extractor` `extract.storey_elevation_system` `extract.column_schedule_table` `extract.column_extractor` `extract.slab_extractor` `ground.query` `ui.show_sheet`

# typical_sequence
1. 问 KL/WKL/L 梁与截面 → 本回合必须先调 extract.pingfa_beam_mark，再按信封 mark/section_mm 作答；某跨的截面、梁顶标高、位置、支座 → extract.beam_extractor（梁平面图，每跨一条）
   问筏板、独立基础、集水坑、基础梁、柱底基础顶面、楼梯、后浇带 → extract.foundation_extractor（kind、mark 筛选）
2. 问轴网 → ground.query 查该图的轴网事实（入库时已提取）
3. 问柱的位置、截面、标高段 → extract.column_extractor；问板厚、板面标高、洞口 → extract.slab_extractor（默认 fields）；问编号板（如某编号筏板）→ extract.slab_extractor（mark=板号，result_kind=instances）
4. 不要用快照 plan_param 当图纸截面
5. 问或审查施工方案 → 先 plan.search / plan.read，作答引方案原文；柱、板区格、编号板再用 extract.column_extractor / extract.slab_extractor 取图纸事实与 fact_ref，只作核对和证据，fact_ref 写进 review.findings.record 的 evidence，构件出现在几张图上就每张图各写一项
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
unresolved；evidence_insufficient；conflict_unresolved
