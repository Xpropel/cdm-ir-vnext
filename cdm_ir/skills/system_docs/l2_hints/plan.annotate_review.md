# when_to_use
模型已经完成图纸事实与方案原文的比较，并且用户要求批注版DOCX时调用。提交 inbox_entry_id 和 annotations；每条包含 finding_id、comment，并提供 anchor_text（从 plan.read 返回的 chunks[].text 原样摘取，≥8 字），或受控 anchor。能力会生成新DOCX、写入Word原生批注并返回 artifact_ref、stored_name 和 download_url。批注作者由平台固定为CADH，模型不能传入或覆盖作者字段。

# do_not
不要传文件系统路径，不要修改原始方案，不要把图纸候选ID当方案锚点，也不要传author或initials。批注引用图纸时必须优先使用正式图号和图名，例如“33/33《厂廊梁板柱结构图》”；内部图框ID不得充当用户可见图号，CAD handle只能在正式图号/图名之后作为追溯字段。模型只调用能力，不需要Office、OfficeCLI或相关使用文档。无法定位的批注必须作为 unmatched 返回，不能静默写到错误段落。
