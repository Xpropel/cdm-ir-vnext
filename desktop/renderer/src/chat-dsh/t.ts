const ZH: Record<string, string> = {
  "row.running": "运行中",
  "row.failed": "失败",
  "row.stopped": "已停止",
  "row.empty": "空结果",
  "row.blocked": "受阻",
  "row.ok": "完成",
  "copy": "复制",
  "copied": "已复制",
  "placeholder.default": "给智能体发消息",
  "placeholder.hero": "描述你想查看或分析的图纸",
  "input.send": "发送消息",
  "input.stop": "停止生成",
  "chat.loadingHistory": "载入历史…",
  "chat.toBottom": "回到底部",
  "message.stopped": "已停止",
};

export type Translate = (key: string, vars?: Record<string, string | number>) => string;

export const t: Translate = (key, vars) => {
  let text = ZH[key] ?? key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.replaceAll(`{${name}}`, String(value));
    }
  }
  return text;
};
