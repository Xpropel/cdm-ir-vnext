# when_to_use
需要某页的工作集分区框（图框/详图/说明区）时调用；drawing_id 省略时取当前作用域的图纸，作用域也没有图纸时扫全部页。每页 limit 默认 16，最多 40（传更大值按 40 返回）；分区多于一页时用 page = page.next 续取，直到 page.next 为空。

# do_not
不要把分区框当成项目图纸清单（那是 extract.sheet_census）。
