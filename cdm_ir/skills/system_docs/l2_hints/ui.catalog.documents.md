# when_to_use
用户问“我上传了什么 / 你在看哪份方案 / 资料入库了吗”时，以及开始审查方案前调用。无参数。返回已上传施工方案（inbox_entry_id、original_name、标题、入库状态 ingested/pending/failed 及 intake_error、章节/段落/表格/图片数、有转写的图片数）和图纸集张数。只读可同轮并行。

# do_not
images_transcribed 恒为 false，只表示本工具不读图片。transcribed_image_count 是 plan.read 会附上转写的图片张数，转写是“图片转写·待核对”，按转写内容说时须照标；其余图片未转写，内容未核对，不得声称读过。页眉页脚里的图片不属正文、不转写，不要说成还没转写完。图片内容看 plan.read 的 data.images，开启方案图片转写后可调 plan.read_images。intake_status 不是 ingested 时不要假装已读原文，按 intake_error 如实说明。图纸清单用 ui.catalog.sheets。答复里称呼方案用原文件名或标题，不写 stored_name 或 file- 开头的存储名。
