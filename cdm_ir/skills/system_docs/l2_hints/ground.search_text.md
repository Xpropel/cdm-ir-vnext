# when_to_use
需要按文本检索 Ground 摘要、再由 Supervisor admit 进闭集时。只读可同轮并行。limit 默认且最多 20（传更大值按 20 返回），不分页；命中被截断时换更具体的 text 再查。
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；问的是正在看的图就传 ui.state.get 的当前图（刚用 ui.show_sheet 切了图，就传切到的那张）。只查这几张图，data.searched 说明查的是哪张图，多张图按图分组（data.groups）。
每条命中带 drawing_id，图号已知时带 formal_number（如 03/12），引用时用它；方案条文用 plan.search 查，三维模型构件等不在任何图上的事实不在结果里。
所给图上没有命中不等于别的图没有：所给图之外还有相关内容时，warnings 里一句话说明另有多少条、在哪些图，需要时照 next_hints 给出的同参换图调用再查。
柱、板提取器按规则从别的图取得的值（跨图取值）不在检索结果里，检索命中的是写出它的那条说明本身；要看某构件的跨图取值，用 extract.column_extractor / extract.slab_extractor 或 review.drawing_evidence_for_plan。

# do_not
不要把检索结果当成已授权事实；不要传 path；不要拿 sheet_ref 等内部 ref 当 drawing_ids。
