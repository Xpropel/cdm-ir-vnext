# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；多张图按图分组返回（data.groups），每张图各自分页：几张图同页时每张图每页最多 40÷张数 条、字节按图均分，没列全的组带 more，照它单独调这张图或翻页。
用户问 KZ 截面、柱表行、标高段、配筋原文时，直接调本能力。ok 信封含 mark / section / elevation_range。没有柱号就不是身份行。每页 limit 默认且最多 40（传更大值按 40 返回），翻页用 page。图上是截面大样式柱表（没有行列式柱表）时，返回的是 extract.column_extractor 读出的柱表行（data.source 为 section_detail），fact_ref 也是它写的；行上没有 fact_ref 时，要引用或画框先调 extract.column_extractor（result_kind=schedule_rows）。

# do_not
禁止把表行抄到平面。禁止就近给无号柱补号。柱涂黑是院内方言，不升格身份。名称标高（unresolved_levels）不要自行填数。
