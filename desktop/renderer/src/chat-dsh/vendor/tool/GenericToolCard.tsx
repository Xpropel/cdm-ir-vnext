import { memo, type ReactNode } from "react";
import {
  compactArgs,
  formatEnvelopeOut,
  parseToolEnvelope,
  resolveCardSummary,
  PLAN_EMPTY_COPY,
  type EnvelopeStatus,
} from "../../envelopeView";
import type { Translate } from "../../t";
import {
  IconApiOutline14,
  IconBrowseOutline16,
  IconCodeOutline16,
  IconEditOutline16,
  IconSearchOutline16,
  IconSparkle16,
} from "../primitives/icons/index";
import { ToolRow, type ToolRowState, type ToolRowVariant } from "./ToolRow";

const VARIANT_TITLES: Record<ToolRowVariant, string> = {
  search: "搜索",
  read: "读取",
  bash: "终端",
  write: "写入",
  edit: "编辑",
  code: "代码",
  others: "工具调用",
};

const TOOL_VARIANTS: Record<string, ToolRowVariant> = {
  bash: "bash",
  pwsh: "bash",
  read: "read",
  web_fetch: "read",
  web_search: "search",
  grep: "search",
  glob: "search",
  write: "write",
  edit: "edit",
  run_code: "code",
  "ui.show_sheet": "read",
  "ui.catalog.sheets": "read",
  "ui.catalog.regions": "read",
  "ui.state.get": "read",
  "ui.selection.resolve": "read",
  "view.object.card": "read",
  "view.object.properties": "read",
  "ground.search_text": "search",
  "ground.query": "search",
  "plan.list": "read",
  "plan.sections": "read",
  "plan.search": "search",
  "plan.cross_check": "read",
  "ui.show_plan_check": "read",
};

const VARIANT_ICONS: Record<ToolRowVariant, ReactNode> = {
  search: <IconSearchOutline16 size={14} />,
  read: <IconBrowseOutline16 size={14} />,
  bash: <IconApiOutline14 size={14} />,
  write: <IconEditOutline16 size={14} />,
  edit: <IconEditOutline16 size={14} />,
  code: <IconCodeOutline16 size={14} />,
  others: <IconSparkle16 size={14} />,
};

function classifyTool(toolName: string): ToolRowVariant {
  return TOOL_VARIANTS[toolName] ?? "others";
}

function firstLine(text: string): string {
  const newline = text.indexOf("\n");
  return newline === -1 ? text : text.slice(0, newline);
}

function deriveSummary(variant: ToolRowVariant, argsRaw: string): string {
  if (!argsRaw) return "";
  try {
    const parsed = JSON.parse(argsRaw) as Record<string, unknown>;
    const keys: Record<ToolRowVariant, string[]> = {
      bash: ["description", "command"],
      read: ["path", "file_path", "url", "drawing_id", "sheet_ref", "plan_filename", "inbox_entry_id"],
      search: ["query", "pattern", "url", "text", "member_id", "param_type"],
      write: ["path", "file_path"],
      edit: ["path", "file_path"],
      code: ["description"],
      others: ["drawing_id", "sheet_ref", "action", "name", "plan_filename"],
    };
    for (const key of keys[variant]) {
      const value = parsed[key];
      if (typeof value === "string" && value) return firstLine(value);
    }
    for (const value of Object.values(parsed)) {
      if (typeof value === "string" && value) return firstLine(value);
    }
  } catch {
    return firstLine(argsRaw);
  }
  return firstLine(argsRaw);
}

function cardState(state: ToolRowState, envelopeStatus: EnvelopeStatus | undefined): ToolRowState {
  if (state === "running") return "running";
  if (envelopeStatus) return envelopeStatus;
  return state;
}

export const GenericToolCard = memo(function GenericToolCard({
  toolName,
  argsRaw,
  output,
  state,
  t,
}: {
  toolName: string;
  argsRaw: string;
  output: string | null;
  state: ToolRowState;
  t: Translate;
}) {
  const variant = classifyTool(toolName);
  const title = toolName || VARIANT_TITLES[variant];
  const envelope = parseToolEnvelope(output);
  const resolved = cardState(state, envelope?.status);
  const argSummary = deriveSummary(variant, argsRaw);
  const summary = resolved === "empty" && (toolName.startsWith("plan.") || toolName === "ui.show_plan_check")
    ? (resolveCardSummary(envelope, PLAN_EMPTY_COPY) || PLAN_EMPTY_COPY)
    : resolveCardSummary(envelope, argSummary);
  const errorSummary = resolved === "error"
    ? [envelope?.errorCode, envelope?.recoveryHint].filter(Boolean).join(" · ") || firstLine(output ?? "")
    : null;
  const body = compactArgs(argsRaw);
  const outText = envelope
    ? formatEnvelopeOut(envelope)
    : output && output.trim()
      ? compactArgs(output)
      : output;
  const chip = resolved === "running" ? null : (envelope?.rawStatus || resolved);
  return (
    <ToolRow
      t={t}
      variant={variant}
      toolName={toolName}
      icon={VARIANT_ICONS[variant]}
      title={title}
      summary={summary}
      body={body}
      output={outText}
      errorSummary={errorSummary}
      statusChip={chip}
      state={resolved}
    />
  );
});
