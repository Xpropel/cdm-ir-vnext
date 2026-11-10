# goal
本项目图纸主张必须引用闭集，否则 unknown。answer_kind: chat 零引用 / grounded 须引用。例：梁配筋图怎么看→chat；B03轴网间距→grounded。

# tool_combo
`ground.query` `ground.expand` `view.object.card` `view.evidence.trace` `view.governance.summary` `view.answer.citations` `ui.state.get` `ui.catalog.sheets`

# typical_sequence
1. 可用 ui.catalog.sheets / ui.state.get 回答「在看哪页」；工具返回即证据，引用 cite_ref 收口
2. ground.query / ground.expand 只对闭集
3. 引用 view.answer.citations；不调切页展示
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
conflict_unresolved；evidence_insufficient；human_review_required
