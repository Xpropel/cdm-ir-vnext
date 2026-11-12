# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；多张图按图分组返回（data.groups），每张图各自分页。
需要门窗表身份行（编号 / 宽 / 高）时调用。每页 limit 默认且最多 40（传更大值按 40 返回），翻页用 page。

# do_not
不要把门窗表行抄到方案侧。
