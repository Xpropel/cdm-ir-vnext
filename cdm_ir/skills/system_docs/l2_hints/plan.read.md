# when_to_use
模型需要阅读已入库技术方案原文时调用。先用 plan.list 或 ui.catalog.documents 取得 inbox_entry_id，再按 offset 分页读取，直到 data.page.next_offset 为 null；只读某一章时传 section（章节号，如 "3.1"）。返回文本段、表格行、章节路径和可复用的 anchor_text；这些是文档阅读内容，不是图纸事实或预先抽取的方案参数。

# do_not
不要把方案原文写入图纸 Ground，不要从方案值推断图纸参数。reading_coverage.embedded_images=not_transcribed 时，若模型没有直接获得原始文档的视觉输入，必须声明图片内容未覆盖。
