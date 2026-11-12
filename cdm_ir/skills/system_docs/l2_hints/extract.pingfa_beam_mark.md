# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；多张图按图分组返回（data.groups），每张图各自分页：几张图同页时每张图每页最多 40÷张数 条、字节按图均分，没列全的组带 more，照它单独调这张图或翻页。
用户问 KL / WKL / L 是什么梁、配筋、跨数时，本回合必须先调本能力再作答；按跨的截面、梁顶标高、位置与支座用 extract.beam_extractor。不要先 ground.search_text，不要用快照 plan_param。ok 信封含 mark / span_count / section_mm。每页 limit 默认且最多 40（传更大值按 40 返回），翻页用 page。

# do_not
不要用图层名或颜色当规则。不要让 LLM 当 producer。不要把未解析编号写成梁身份。快照方案参数不是图纸截面；只加来源声明不算作答。
