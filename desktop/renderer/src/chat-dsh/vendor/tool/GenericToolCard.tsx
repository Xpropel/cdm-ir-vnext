import { memo, type ReactNode } from "react";
import {
  canonicalCapabilityId,
  compactArgs,
  emptyCopyFor,
  errorCodeLabel,
  formatEnvelopeOut,
  parseToolEnvelope,
  resolveCardSummary,
  statusChipLabel,
  summarizeToolArgs,
  toolTitle,
  toolWireName,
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

const TOOL_VARIANTS: Record<string, ToolRowVariant> = {
  bash: "bash",
  pwsh: "bash",
  read: "read",
  read_image: "read",
  web_fetch: "read",
  web_search: "search",
  grep: "search",
  glob: "search",
  write: "write",
  edit: "edit",
  str_replace_editor: "edit",
  run_code: "code",
  "ui.show_sheet": "read",
  "ui.show_scene": "read",
  "ui.catalog.sheets": "read",
  "ui.catalog.regions": "read",
  "ui.state.get": "read",
  "ui.selection.resolve": "read",
  "view.object.card": "read",
  "view.object.properties": "read",
  "ground.search_text": "search",
  "ground.query": "search",
  "ground.expand": "read",
  "plan.list": "read",
  "plan.read": "read",
  "plan.sections": "read",
  "plan.search": "search",
  "plan.locate": "search",
  "plan.cross_check": "read",
  "plan.annotate_review": "write",
  "review.full_plan_against_drawings": "read",
  "review.drawing_evidence_for_plan": "search",
  "review.findings.record": "write",
  "review.findings.list": "read",
  "ui.show_plan_check": "read",
  "ui.reveal_findings": "read",
  "ui.catalog.documents": "read",
};

/** The host reports wire names (ui_show_sheet); fixtures and envelopes may carry dotted ids. */
const VARIANT_BY_WIRE_NAME = new Map(
  Object.entries(TOOL_VARIANTS).map(([name, variant]) => [toolWireName(name), variant] as const),
);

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
  return VARIANT_BY_WIRE_NAME.get(toolWireName(toolName)) ?? "others";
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
  const envelope = parseToolEnvelope(output);
  const capabilityId = envelope?.capabilityId || canonicalCapabilityId(toolName);
  const variant = classifyTool(capabilityId);
  const title = toolTitle(capabilityId);
  const resolved = cardState(state, envelope?.status);
  const argSummary = summarizeToolArgs(capabilityId, argsRaw) || deriveSummary(variant, argsRaw);
  const emptyCopy = emptyCopyFor(capabilityId);
  const summary = resolved === "empty" && emptyCopy
    ? (resolveCardSummary(envelope, emptyCopy) || emptyCopy)
    : resolveCardSummary(envelope, argSummary);
  const errorSummary = resolved === "error"
    ? [errorCodeLabel(envelope?.errorCode ?? ""), envelope?.recoveryHint].filter(Boolean).join(" · ")
      || firstLine(output ?? "")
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
      titleTooltip={capabilityId}
      summary={summary}
      body={body}
      output={outText}
      errorSummary={errorSummary}
      statusChip={chip}
      statusLabel={chip ? statusChipLabel(chip, envelope) : null}
      state={resolved}
    />
  );
});
