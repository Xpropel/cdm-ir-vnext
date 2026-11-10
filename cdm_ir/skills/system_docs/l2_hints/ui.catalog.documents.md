# when_to_use
用户问“我上传了什么 / 你在看哪份方案 / 资料入库了吗”时，以及开始审查方案前调用。无参数。返回已上传施工方案（inbox_entry_id、original_name、标题、入库状态 ingested/pending/failed 及 intake_error、章节/段落/表格/图片数）和图纸集张数。只读可同轮并行。

# do_not
images_transcribed 恒为 false：方案内嵌图片未转写，不得声称读过图片内容。intake_status 不是 ingested 时不要假装已读原文，按 intake_error 如实说明。图纸清单用 ui.catalog.sheets。
