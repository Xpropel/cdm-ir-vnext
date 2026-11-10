# when_to_use
需要按文本检索 Ground 摘要、再由 Supervisor admit 进闭集时。只读可同轮并行。limit 默认且最多 20（传更大值按 20 返回），不分页；命中被截断时换更具体的 text 再查。

# do_not
不要把检索结果当成已授权事实；不要传 path。
