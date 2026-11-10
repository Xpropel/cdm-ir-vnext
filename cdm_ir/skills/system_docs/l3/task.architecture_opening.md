# goal
只从已引用洞口几何、原文编号、表列与宿主证据组装；缺槽位则暴露，不编造。

# tool_combo
`ground.query` `ground.expand` `workspace.compose` `governance.validate` `ui.state.get` `ui.catalog.sheets` `ui.show_sheet`

# typical_sequence
1. ground.query / ground.expand 收集闭集证据
2. workspace.compose
3. governance.validate
4. 需要底图：ui.catalog.sheets → ui.show_sheet
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
conflict_unresolved；evidence_insufficient；human_review_required
