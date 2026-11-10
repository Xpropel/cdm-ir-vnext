# when_to_use
看整栋/层/专业场景。整栋 building。看单个构件：先 view.render.request(object_revision_ref, dimension=3d, format=html) 拿 artifact_ref，再以 scene_scope="object:building_object_id:<对象id>" 加该 artifact_ref 展示。新对话切 3D 用本工具，不要用 ui.show_sheet(view_mode=3d)。同时切模式时配对 ui.set_display_mode。

# do_not
不要冒充切模式。独占执行。对象作用域必须带 view.render.request 返回的 artifact_ref，不要自造对象 id。
