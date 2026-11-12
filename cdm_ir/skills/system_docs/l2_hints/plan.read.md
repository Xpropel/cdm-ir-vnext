# when_to_use
模型需要阅读已入库技术方案原文时调用。先用 plan.list 或 ui.catalog.documents 取得 inbox_entry_id，再按 offset 分页读取，直到 data.page.next_offset 为 null；每页 limit 最多 50（传更大值按 50 返回）。只读某一章时传 section（章节号如 "3" 或 "3.1"，也可传章节标题如 "3.1混凝土质量要求"），章包含其下各小节。每段（data.chunks）返回 paragraph_id、section_path（章节号）、section（所在章节标题，记录问题时原样填 plan_anchor.section）和原文 text（含表格行；plan.annotate_review 的 anchor_text 从 text 中原样摘取）；data.sections 给出本页章节的完整路径（如 "三、施工部署/3.1混凝土质量要求"）。这些是文档阅读内容，不是图纸事实或预先抽取的方案参数。结果带 reading_notes 时按其口径判断。
本页的嵌入图片列在 data.images（image_id、章节、紧前段落 paragraph_id；“详见下表”后的表常是图片）。开启方案图片转写后，已转写的图带 transcript（label 为“图片转写·待核对”，rows 为表格逐格，free_text 为图中文字）；transcript_status=not_run 或 omitted 的图要用时调 plan.read_images（next_hints 给出参数）；skipped_decorative、unsupported_format 的图不转写。
Word 图形（文本框、组合图形，如带标注的示意图）既不是图片也不在正文里：data.figures 列出本页的图形（figure_id、章节、紧前段落）和其中文本框的逐字文字（label 为“图形内文本框文字”，是方案原文，但图形本身未读，引用时注明出自 Word 图形和 figure_id）；figure_kind 为 chart、diagram 的图表和 SmartArt，文字也未读。有图形时 reading_coverage.embedded_images 至多为 partially_transcribed。

# do_not
不要把方案原文写入图纸 Ground，不要从方案值推断图纸参数。引用图片转写时必须注明“图片转写·待核对”和图片位置（章节和第几张图，如“1.3 节的表格图片”；不写 img: 开头的 image_id，它只用作 plan.read_images 的参数），不得说成方案原文或“已核对”“校验通过”。reading_coverage.embedded_images 为 not_transcribed 或 partially_transcribed 时，若模型没有直接获得原始文档的视觉输入，必须声明未转写图片的内容未覆盖。
