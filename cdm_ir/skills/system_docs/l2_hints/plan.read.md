# when_to_use
模型需要阅读已入库技术方案原文时调用。先用 plan.list 或 ui.catalog.documents 取得 inbox_entry_id，再按 offset 分页读取，直到 data.page.next_offset 为 null；每页 limit 最多 50（传更大值按 50 返回）。只读某一章时传 section（章节号如 "3" 或 "3.1"，也可传章节标题如 "3.1混凝土质量要求"），章包含其下各小节。每段（data.chunks）返回 paragraph_id、section_path（章节号）、section（所在章节标题，记录问题时原样填 plan_anchor.section）和原文 text（含表格行；plan.annotate_review 的 anchor_text 从 text 中原样摘取）；data.sections 给出本页章节的完整路径（如 "三、施工部署/3.1混凝土质量要求"）。这些是文档阅读内容，不是图纸事实或预先抽取的方案参数。

# do_not
不要把方案原文写入图纸 Ground，不要从方案值推断图纸参数。reading_coverage.embedded_images=not_transcribed 时，若模型没有直接获得原始文档的视觉输入，必须声明图片内容未覆盖。
