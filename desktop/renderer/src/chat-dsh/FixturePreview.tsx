import { useEffect, useMemo, useState } from "react";
import { getSessionEvents, type DshSessionEvent } from "../api/bridge";
import { DshComposer } from "./DshComposer";
import { DshTranscript } from "./DshTranscript";
import { HistoryFab } from "./HistoryFab";
import { projectTranscript, type DshEvent } from "./project";
import { t } from "./t";
import "./vendor/theme/base.css";
import "./vendor/theme/design-platform.css";
import "./vendor/theme/gradient-shadow-text.css";
import "./vendor/theme/scrollbar.css";
import rootCss from "./vendor/conversation/ConversationRoot.module.css";
import "./drawer.css";

export const CHAT_REWRITE_FIXTURE_EVENTS = [
  {
    type: "turn/start",
    seq: 1,
    data: { turn: 1 },
  },
  {
    type: "user/message",
    seq: 2,
    data: {
      turn: 1,
      content: [{ type: "text", text: "打开S01" }],
      source: { kind: "user" },
    },
  },
  {
    type: "assistant/chunk",
    seq: 3,
    data: {
      turn: 1,
      step: 1,
      chunk: { type: "reasoning-delta", index: 0, text: "先对轴号，确认 S01 是结构平面。\n再调目录定位图纸。" },
    },
  },
  {
    type: "tool/call",
    seq: 4,
    data: {
      turn: 1,
      callId: "call-show-s01",
      name: "ui.show_sheet",
      arguments: JSON.stringify({ drawing_id: "S01", action: "show_sheet" }, null, 2),
    },
  },
  {
    type: "tool/result",
    seq: 5,
    data: {
      turn: 1,
      callId: "call-show-s01",
      isError: false,
      content: [{ type: "text", text: "shown S01" }],
    },
  },
  {
    type: "assistant/message",
    seq: 6,
    data: {
      turn: 1,
      content: [
        { type: "reasoning", text: "先对轴号，确认 S01 是结构平面。\n再调目录定位图纸。" },
        { type: "text", text: "已打开 S01。" },
      ],
    },
  },
  {
    type: "turn/end",
    seq: 7,
    data: { turn: 1, reason: { kind: "completed" } },
  },
  {
    type: "turn/start",
    seq: 8,
    data: { turn: 2 },
  },
  {
    type: "user/message",
    seq: 9,
    data: {
      turn: 2,
      content: [{ type: "text", text: "你好，这是纯聊天。" }],
      source: { kind: "user" },
    },
  },
  {
    type: "assistant/chunk",
    seq: 10,
    data: {
      turn: 2,
      step: 1,
      chunk: { type: "reasoning-delta", index: 0, text: "用户只是打招呼，不必调工具。" },
    },
  },
  {
    type: "assistant/message",
    seq: 11,
    data: {
      turn: 2,
      content: [
        { type: "reasoning", text: "用户只是打招呼，不必调工具。" },
        { type: "text", text: "你好，我在。直接说图号或构件即可。" },
      ],
    },
  },
  {
    type: "turn/end",
    seq: 12,
    data: { turn: 2, reason: { kind: "completed" } },
  },
  {
    type: "turn/start",
    seq: 13,
    data: { turn: 3 },
  },
  {
    type: "user/message",
    seq: 14,
    data: {
      turn: 3,
      content: [{ type: "text", text: "用 Markdown 说明板的成立条件" }],
      source: { kind: "user" },
    },
  },
  {
    type: "assistant/message",
    seq: 15,
    data: {
      turn: 3,
      content: [
        {
          type: "text",
          text: [
            "## 板身份",
            "",
            "一块板成立，当且仅当先对轴号，图形是封闭四边形，且类型编号在正中央。",
            "",
            "这段含 **加粗**、*斜体* 和 `LB h=120` 行内代码。",
            "",
            "- 没有编号就不是板",
            "- 外伸、图框都不继承编号",
            "- 禁止就近文字回退",
            "",
            "```ts",
            "const slab = { id: \"LB1\", closed: true };",
            "if (!slab.closed) throw new Error(\"not a slab\");",
            "```",
            "",
            "| 条件 | 结果 |",
            "| --- | --- |",
            "| 有编号且铺在梁架上 | 成立 |",
            "| 只有空胞没有编号 | 不是板 |",
          ].join("\n"),
        },
      ],
    },
  },
  {
    type: "turn/end",
    seq: 16,
    data: { turn: 3, reason: { kind: "completed" } },
  },
];

function envelopeText(value: Record<string, unknown>, recovery?: string): string {
  const lines = [String(value.summary ?? "")];
  if (recovery) lines.push(recovery);
  lines.push(JSON.stringify(value, null, 2));
  return lines.join("\n");
}

const LONG_SHEET_ARG = JSON.stringify({
  drawing_id: "S01-超长图号-基础平面配筋图-一层-轴线A至K-开间3600乘4800-用于窄抽屉换行验收",
  view_mode: "2d",
  notes: "abcdefghijklmnopqrstuvwxyz".repeat(8),
}, null, 2);

export const CHAT_TOOLS_FIXTURE_EVENTS: DshEvent[] = [
  { type: "turn/start", seq: 1, data: { turn: 1 } },
  {
    type: "user/message",
    seq: 2,
    data: { turn: 1, content: [{ type: "text", text: "打开 S01" }], source: { kind: "user" } },
  },
  {
    type: "assistant/chunk",
    seq: 3,
    data: { turn: 1, chunk: { type: "tool-call-delta", id: "call-catalog", name: "ui.catalog.sheets", argumentsDelta: "{" } },
  },
  {
    type: "tool/call",
    seq: 4,
    data: { turn: 1, callId: "call-catalog", name: "ui.catalog.sheets", arguments: "{}" },
  },
  {
    type: "tool/result",
    seq: 5,
    data: {
      turn: 1,
      callId: "call-catalog",
      name: "ui.catalog.sheets",
      isError: false,
      content: [{
        type: "text",
        text: envelopeText({
          ok: true,
          status: "ok",
          capability_id: "ui.catalog.sheets",
          summary: "目录 12 页，含 S01 基础平面。",
          data: { sheets: [{ drawing_id: "S01", title: "基础平面配筋图" }, { drawing_id: "S02", title: "一层梁配筋" }] },
          counts: { returned: 12, total: 12, truncated: false },
          error: null,
        }),
      }],
    },
  },
  {
    type: "tool/call",
    seq: 6,
    data: { turn: 1, callId: "call-show", name: "ui.show_sheet", arguments: LONG_SHEET_ARG },
  },
  {
    type: "tool/result",
    seq: 7,
    data: {
      turn: 1,
      callId: "call-show",
      name: "ui.show_sheet",
      isError: false,
      content: [{
        type: "text",
        text: envelopeText({
          ok: true,
          status: "ok",
          capability_id: "ui.show_sheet",
          summary: "已打开 S01（2d）。",
          data: { opened_refs: ["sheet:S01"], view_mode: "2d", command: { action: "show_sheet", drawing_id: "S01" } },
          counts: { returned: 1, truncated: false },
          error: null,
        }),
      }],
    },
  },
  {
    type: "assistant/message",
    seq: 8,
    data: { turn: 1, content: [{ type: "text", text: "已打开 S01。" }] },
  },
  { type: "turn/end", seq: 9, data: { turn: 1, reason: { kind: "completed" } } },
  { type: "turn/start", seq: 10, data: { turn: 2 } },
  {
    type: "user/message",
    seq: 11,
    data: { turn: 2, content: [{ type: "text", text: "搜索 ZZZ_NO_SUCH_TOKEN" }], source: { kind: "user" } },
  },
  {
    type: "tool/call",
    seq: 12,
    data: { turn: 2, callId: "call-empty", name: "ground.search_text", arguments: JSON.stringify({ query: "ZZZ_NO_SUCH_TOKEN" }) },
  },
  {
    type: "tool/result",
    seq: 13,
    data: {
      turn: 2,
      callId: "call-empty",
      name: "ground.search_text",
      isError: false,
      content: [{
        type: "text",
        text: envelopeText({
          ok: true,
          status: "empty",
          capability_id: "ground.search_text",
          summary: "按给定条件查过了，没有命中。",
          data: { facts: [], items: [] },
          counts: { returned: 0, total: 0, truncated: false },
          error: null,
        }),
      }],
    },
  },
  { type: "turn/end", seq: 14, data: { turn: 2, reason: { kind: "completed" } } },
  { type: "turn/start", seq: 15, data: { turn: 3 } },
  {
    type: "user/message",
    seq: 16,
    data: { turn: 3, content: [{ type: "text", text: "调用 extract.column_extractor" }], source: { kind: "user" } },
  },
  {
    type: "tool/call",
    seq: 17,
    data: { turn: 3, callId: "call-stub", name: "extract.column_extractor", arguments: "{}" },
  },
  {
    type: "tool/result",
    seq: 18,
    data: {
      turn: 3,
      callId: "call-stub",
      name: "extract.column_extractor",
      isError: false,
      content: [{
        type: "text",
        text: envelopeText({
          ok: false,
          status: "error",
          capability_id: "extract.column_extractor",
          summary: "extract.column_extractor 失败：本波未启用。",
          data: null,
          counts: { returned: 0, truncated: false },
          error: {
            code: "not_enabled",
            message: "capability is not enabled: extract.column_extractor",
            recovery_hint: "本波未启用 extract.column_extractor。轴网用 extract.axis_grid；页/区/图签用 extract.sheet_census / extract.region_extractor / extract.title_block_extractor。不要重试同一 stub。",
          },
        }, "本波未启用 extract.column_extractor。轴网用 extract.axis_grid；页/区/图签用 extract.sheet_census / extract.region_extractor / extract.title_block_extractor。不要重试同一 stub。"),
      }],
    },
  },
  { type: "turn/end", seq: 19, data: { turn: 3, reason: { kind: "completed" } } },
  { type: "turn/start", seq: 20, data: { turn: 4 } },
  {
    type: "user/message",
    seq: 21,
    data: { turn: 4, content: [{ type: "text", text: "打开被挡住的场景" }], source: { kind: "user" } },
  },
  {
    type: "tool/call",
    seq: 22,
    data: { turn: 4, callId: "call-blocked", name: "ui.show_scene", arguments: JSON.stringify({ scene_scope: "building:demo" }) },
  },
  {
    type: "tool/result",
    seq: 23,
    data: {
      turn: 4,
      callId: "call-blocked",
      name: "ui.show_scene",
      isError: false,
      content: [{
        type: "text",
        text: envelopeText({
          ok: false,
          status: "blocked",
          capability_id: "ui.show_scene",
          summary: "画布未连接，无法切到三维场景。",
          data: { reason_code: "frontend_not_connected", view_status: "blocked" },
          counts: { returned: 0, truncated: false },
          error: {
            code: "precondition_missing",
            message: "frontend_not_connected",
            recovery_hint: "等画布 EventSource 连上后再调；认路用 ui.catalog.sheets 或 extract.sheet_census。",
          },
        }),
      }],
    },
  },
  { type: "turn/end", seq: 24, data: { turn: 4, reason: { kind: "completed" } } },
];

export function FixturePreview() {
  const liveId = new URLSearchParams(window.location.search).get("live");
  const cards = new URLSearchParams(window.location.search).get("cards");
  const [liveEvents, setLiveEvents] = useState<DshSessionEvent[] | null>(null);
  const [liveError, setLiveError] = useState<string | null>(null);
  useEffect(() => {
    document.body.toggleAttribute("data-ds-dark-theme", true);
    document.documentElement.dataset.theme = "dark";
  }, []);
  useEffect(() => {
    if (!liveId) return;
    void getSessionEvents(liveId, 0)
      .then((result) => setLiveEvents(result.dsh_events ?? []))
      .catch((error: unknown) => {
        setLiveError(error instanceof Error ? error.message : String(error));
      });
  }, [liveId]);
  const events: DshEvent[] = liveEvents
    ?? (cards === "tools" ? CHAT_TOOLS_FIXTURE_EVENTS : CHAT_REWRITE_FIXTURE_EVENTS);
  const projected = useMemo(() => projectTranscript(events), [events]);
  useEffect(() => {
    const nodes = document.querySelectorAll("[data-dsh-assistant]");
    nodes[nodes.length - 1]?.scrollIntoView({ block: "nearest" });
    if (new URLSearchParams(window.location.search).get("expand") !== "1") return;
    const params = new URLSearchParams(window.location.search);
    const expand = params.get("expand") === "1";
    const focus = params.get("focus");
    const timer = window.setTimeout(() => {
      if (expand) {
        document.querySelectorAll("[data-dsh-tool] [data-disclosure-row]").forEach((row) => {
          if (row instanceof HTMLElement) row.click();
        });
      }
      if (focus) {
        document.querySelector(`[data-dsh-tool="${focus}"]`)?.scrollIntoView({ block: "center" });
      }
    }, 80);
    return () => window.clearTimeout(timer);
  }, [projected.items]);
  return (
    <div
      className="dsh-chat-root"
      data-dsh-chat=""
      data-theme="dark"
      data-chat-rewrite-fixture=""
      data-live={liveId || undefined}
    >
      <div className={rootCss.root} data-phase="active">
        <header className={rootCss.header}>
          <div className={rootCss.titleRow}>夹具预览</div>
        </header>
        <div className={`${rootCss.scrollBody} dsh-chat-scroll`} data-conversation-scroll="">
          {liveError ? <div className="dsh-chat-error">{liveError}</div> : null}
          {liveId && liveEvents === null && !liveError ? (
            <div className="dsh-chat-hero">载入现场事件…</div>
          ) : (
            <DshTranscript items={projected.items} running={false} />
          )}
        </div>
        <div className={`${rootCss.composerSeat} dsh-chat-composer`} data-composer-seat="">
          <div className={rootCss.composerStack}>
            <DshComposer hero />
          </div>
        </div>
      </div>
      <HistoryFab />
      <p hidden>{t("placeholder.hero")}</p>
    </div>
  );
}
