# goal
只检查对象卡、关系与三维就绪；渲染只回报 artifact_ref，不产像素。

# tool_combo
`view.object.card` `view.object.relations` `view.3d.readiness` `view.render.request` `view.render.scene` `ui.state.get` `ui.catalog.sheets` `ui.catalog.regions` `ui.show_sheet` `ui.show_scene` `ui.set_display_mode` `view.sheet.render`

# typical_sequence
1. view.object.card / view.object.relations / view.3d.readiness
2. 对象渲染用 view.render.request；场景范围用 view.render.scene
3. 切到主体模型界面：ui.set_display_mode(mode=building)。看某层/某专业/整栋内容：view.render.scene → ui.show_scene(scene_scope, artifact_ref)。整栋用 building 或 project。禁止用 ui.show_sheet 冒充场景，禁止用 show_scene 冒充模式切换。2D 底图才 ui.catalog.sheets → ui.show_sheet
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
conflict_unresolved；evidence_insufficient；human_review_required；tool_failed
