# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；多张图按图分组返回（data.groups），每张图各自分页：几张图同页时每张图每页最多 40÷张数 条、字节按图均分，没列全的组带 more，照它单独调这张图或翻页。
用户问剖面/索引指哪一页、索引圈绑上几条时，直接调本能力。ok 信封含 bound/unbound 与 reason_counts。每页 limit 默认且最多 40（传更大值按 40 返回），翻页用 page。

# do_not
禁止就近猜页。配不上给 unresolved + reason。索引圈同径不必在轴线延长线上，直径是证据不是唯一门槛。
