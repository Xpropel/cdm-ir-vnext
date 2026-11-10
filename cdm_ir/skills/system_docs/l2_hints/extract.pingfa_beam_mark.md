# when_to_use
用户问 KL / WKL / L 是什么梁、截面、跨数时，本回合必须先调本能力再作答。drawing_id 可省；不要传 unknown。不要先 ground.search_text，不要用快照 plan_param。ok 信封含 mark / span_count / section_mm。每页 limit 默认且最多 40（传更大值按 40 返回），翻页用 page。

# do_not
不要用图层名或颜色当规则。不要让 LLM 当 producer。不要把未解析编号写成梁身份。快照方案参数不是图纸截面；只加来源声明不算作答。
