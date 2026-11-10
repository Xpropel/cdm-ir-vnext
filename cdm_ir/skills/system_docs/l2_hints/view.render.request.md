# when_to_use
渲染单个已提交台账对象。3D 直出构件包：点选/查询拿到对象后，用 view.render.request(object_revision_ref, dimension=3d, format=html) 得 artifact_ref，再 ui.show_scene(scene_scope="object:building_object_id:<id>", artifact_ref=…) 展示；跨层构件的全部分段会一起渲染。dimension=2d format=png 出平面截图。

# do_not
不要传路径或字节，输入只有 object_revision_ref/dimension/format。整栋、楼层、专业场景不走这里，直接用 ui.show_scene 的场景作用域。
