# when_to_use
打开某页：ui.show_sheet(drawing_id, view_mode)。可省略 drawing_id，用 snapshot 当前/上次 2D 页。不要先 render。view_mode=3d 是历史兼容；新对话切 3D 用 ui.show_scene。同时切模式时配对 ui.set_display_mode。

# do_not
不要用 render 代替打开。独占执行。无当前页时不要猜页，补 drawing_id 或先开一张 2D 页。
