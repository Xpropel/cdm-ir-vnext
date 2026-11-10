# goal
在闭集 Ground 上检索、提取并度量轴网；草案只经 compose；切页只用已授权展示工具。answer_kind: chat 零引用 / grounded 须引用。例：梁配筋图怎么看→chat；B03轴网间距→grounded。

# tool_combo
`ground.search_text` `ground.query` `ground.expand` `extract.axis_grid` `compute.measure_distance` `workspace.compose` `governance.validate` `ui.state.get` `ui.catalog.sheets` `ui.show_sheet`

# typical_sequence
1. ground.search_text
2. extract.axis_grid（空 fact_refs 合法，按 scope 扫）
3. compute.measure_distance（两 member ref）
4. workspace.compose
5. 需要看已编译底图：ui.catalog.sheets → ui.show_sheet。目录/状态 ok 后引用 cite_ref 收口，不要重复调用。禁止因此改走对象/场景 raster 请求。
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
conflict_unresolved；evidence_insufficient；human_review_required；tool_failed
