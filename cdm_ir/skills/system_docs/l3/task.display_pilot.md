# goal
打开/查看/切到某页只用 ui.show_sheet。切页 accepted/blocked；artifact_ref 只属于 view.sheet.render。明确要求生成图片才 render。域界：切页。

# tool_combo
`ui.show_sheet` `view.sheet.render`

# typical_sequence
1. ui.catalog.sheets
2. ui.show_sheet
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
evidence_insufficient；human_review_required；tool_failed
