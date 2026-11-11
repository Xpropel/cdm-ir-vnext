# goal
从已导入 Ground、已度量距离与对象卡组装柱草案；缺证据则 unknown。

# tool_combo
`ground.search_text` `ground.query` `ground.expand` `extract.column_extractor` `compute.measure_distance` `workspace.compose` `governance.validate` `view.object.card` `ui.state.get` `ui.catalog.sheets` `ui.show_sheet`

# typical_sequence
1. ground.search_text / ground.query 钉柱号
2. extract.column_extractor 取柱轮廓、柱号、截面与标高段，引用卡片 fact_ref；查不到或失败则 unknown，不编轮廓
3. compute.measure_distance；view.object.card
4. workspace.compose
5. 需要底图：ui.catalog.sheets → ui.show_sheet
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
conflict_unresolved；evidence_insufficient；human_review_required；tool_failed
