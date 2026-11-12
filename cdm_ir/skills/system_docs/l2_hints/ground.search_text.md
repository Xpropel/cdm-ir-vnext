# when_to_use
需要按文本检索 Ground 摘要、再由 Supervisor admit 进闭集时。只读可同轮并行。limit 默认且最多 20（传更大值按 20 返回），不分页；命中被截断时换更具体的 text 再查。
默认只查画布当前显示的图（没有画布状态时查会话的图）；要查别的图，drawing_id 传正式图号（如 03/12）或图纸 id；要查全项目传 drawing_id: all。data.searched 说明这次查的是哪张图。
刚用 ui.show_sheet 切了图就检索时，显式传 drawing_id：渲染端回报新画布状态可能有延迟，不传可能还在查旧图。
每条命中带 drawing_id，图号已知时带 formal_number（如 03/12），引用时用它；方案条文、三维模型构件等不在任何图上的事实只在全项目检索里出现，也不带图号。
当前图没有命中不等于全项目没有，需要时再用 all 查一遍。
柱、板提取器按规则从别的图取得的值（跨图取值）不在检索结果里，检索命中的是写出它的那条说明本身；要看某构件的跨图取值，用 extract.column_extractor / extract.slab_extractor 或 review.drawing_evidence_for_plan。

# do_not
不要把检索结果当成已授权事实；不要传 path；不要拿 sheet_ref 等内部 ref 当 drawing_id。
