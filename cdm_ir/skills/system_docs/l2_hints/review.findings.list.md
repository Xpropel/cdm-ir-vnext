# when_to_use
回顾已记录的审查问题时调用。可按 inbox_entry_id、drawing_id（或正式图号；认不出的在 warnings 里说明）、severities、status（open/withdrawn/all，默认 open）过滤；limit 默认 20，最多 50（传更大值按 50 返回）。卡片含 finding_id、标题、严重度、类别、理由、方案引用和证据图纸，不含坐标；counts 给按严重度、按图纸的计数。只读可同轮并行。

# do_not
不要把卡片当图纸事实再写回。要在图上显示用 ui.reveal_findings，不要自己拼坐标；修改或撤回用 review.findings.record。答复用户时不列 finding_id（rf-…）：用标签（label）和图号指代问题，严重度写严重/高/中/低（critical=严重、high=高、medium=中、low=低，与卡片一致），状态说未撤回/已撤回，不写 open/withdrawn。
