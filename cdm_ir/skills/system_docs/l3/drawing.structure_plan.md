# goal
结构平面：图纸几何/截面/配筋必须本回合先调 extract.*。快照 plan_param 是施工方案侧，不得当图纸事实；仅加来源声明不算作答。域界：图纸走 extract.*。

# tool_combo
`extract.axis_grid` `extract.pingfa_beam_mark` `extract.storey_elevation_system` `extract.column_schedule_table` `ground.query` `ui.show_sheet`

# typical_sequence
1. 问 KL/WKL/L 梁与截面 → 本回合必须先调 extract.pingfa_beam_mark，再按信封 mark/section_mm 作答
2. 问轴网 → extract.axis_grid
3. 不要用快照 plan_param 当图纸截面
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
unresolved；evidence_insufficient；conflict_unresolved
