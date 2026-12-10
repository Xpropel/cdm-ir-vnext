import type { DshSessionEvent } from "../api/bridge";
import { parseToolEnvelope, resolveToolCardState, sheetNumbersFromEnvelope } from "./envelopeView";

export type DshEvent = DshSessionEvent;

export type AssistantBlock =
  | { kind: "text"; text: string }
  | { kind: "reasoning"; text: string; startedAtMs?: number; durationMs?: number };

export type TurnTimingMeta = {
  startMs: number | null;
  endMs: number | null;
  durationMs: number | null;
  toolCount: number;
};

export type TranscriptItem =
  | { kind: "user"; key: string; turnId: string; text: string }
  | {
      kind: "assistant";
      key: string;
      turnId: string;
      blocks: AssistantBlock[];
      streaming: boolean;
      interrupted: boolean;
    }
  | {
      kind: "tool";
      key: string;
      turnId: string;
      callId: string;
      toolName: string;
      argsRaw: string;
      output: string | null;
      state: "running" | "ok" | "empty" | "blocked" | "error";
    }
  | { kind: "system"; key: string; turnId: string; text: string };

const RUNTIME_MARKERS = [
  "Current runtime context.",
  "This snapshot supersedes earlier runtime-context",
  "runtime-context snapshot",
];

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function nestedMessage(data: Record<string, unknown>): Record<string, unknown> {
  return asRecord(data.message);
}

function turnIdOf(data: Record<string, unknown>, fallback = "turn-1"): string {
  const turn = data.turn;
  if (typeof turn === "number" && turn > 0) return `turn-${turn}`;
  if (typeof turn === "string" && turn.trim()) {
    return turn.startsWith("turn-") ? turn : `turn-${turn}`;
  }
  return fallback;
}

function textOf(data: Record<string, unknown>): string {
  const from = [data, nestedMessage(data)];
  for (const container of from) {
    if (typeof container.text === "string" && container.text) return container.text;
    const content = container.content;
    if (Array.isArray(content)) {
      return content
        .map((block) => {
          const row = asRecord(block);
          if (typeof row.text === "string") return row.text;
          return "";
        })
        .join("");
    }
  }
  return "";
}

function sourceOf(data: Record<string, unknown>): Record<string, unknown> {
  for (const container of [data, nestedMessage(data)]) {
    const source = container.source;
    if (source && typeof source === "object") return source as Record<string, unknown>;
  }
  return {};
}

function isRuntimeContext(data: Record<string, unknown>): boolean {
  const source = sourceOf(data);
  const kind = String(source.kind ?? "").trim();
  const plugin = String(source.plugin ?? "").trim();
  const form = String(source.form ?? "").trim();
  if (kind === "plugin" && (plugin.includes("system-prompt") || form === "snapshot")) return true;
  if (kind && kind !== "user") return true;
  const text = textOf(data);
  return RUNTIME_MARKERS.some((marker) => text.includes(marker));
}

function callIdOf(data: Record<string, unknown>): string {
  const source = sourceOf(data);
  for (const container of [data, nestedMessage(data), source]) {
    for (const key of ["callId", "toolCallId", "call_id"]) {
      const value = container[key];
      if (typeof value === "string" && value) return value;
    }
    const content = container.content;
    if (Array.isArray(content)) {
      for (const block of content) {
        const row = asRecord(block);
        for (const key of ["toolCallId", "callId", "call_id"]) {
          const value = row[key];
          if (typeof value === "string" && value) return value;
        }
      }
    }
  }
  return "";
}

function toolNameOf(data: Record<string, unknown>): string {
  for (const container of [data, nestedMessage(data)]) {
    for (const key of ["name", "toolName", "tool_name"]) {
      const value = container[key];
      if (typeof value === "string" && value) return value;
    }
  }
  return "";
}

function argsRawOf(data: Record<string, unknown>): string {
  for (const container of [data, nestedMessage(data)]) {
    if ("arguments" in container) {
      const value = container.arguments;
      return typeof value === "string" ? value : JSON.stringify(value ?? {}, null, 2);
    }
    if (typeof container.argsRaw === "string") return container.argsRaw;
  }
  return "";
}

function resultTextOf(data: Record<string, unknown>): string {
  const content = nestedMessage(data).content ?? data.content;
  if (Array.isArray(content)) {
    return content
      .map((block) => {
        const row = asRecord(block);
        if (typeof row.text === "string") return row.text;
        const nested = row.content;
        if (Array.isArray(nested)) {
          return nested
            .map((part) => {
              const item = asRecord(part);
              return typeof item.text === "string" ? item.text : "";
            })
            .join("");
        }
        return JSON.stringify(row, null, 2);
      })
      .join("\n");
  }
  if (typeof data.text === "string") return data.text;
  return "";
}

function isError(data: Record<string, unknown>): boolean {
  if (data.isError === true) return true;
  if (data.error && typeof data.error === "object") return true;
  return false;
}

/** Providers call chain-of-thought "reasoning" or "thinking"; both become a collapsed reasoning row. */
function isReasoningKind(kind: string): boolean {
  return kind === "reasoning" || kind === "thinking";
}

function compactBlocks(blocks: (AssistantBlock | undefined)[]): AssistantBlock[] {
  return blocks.filter((block): block is AssistantBlock => block !== undefined);
}

function makeReasoningBlock(
  text: string,
  startedAtMs?: number,
  durationMs?: number,
): Extract<AssistantBlock, { kind: "reasoning" }> {
  const block: Extract<AssistantBlock, { kind: "reasoning" }> = { kind: "reasoning", text };
  if (typeof startedAtMs === "number") block.startedAtMs = startedAtMs;
  if (typeof durationMs === "number") block.durationMs = durationMs;
  return block;
}

function writeTextBlock(
  blocks: (AssistantBlock | undefined)[],
  kind: "text" | "reasoning",
  text: string,
  index: number | undefined,
  eventTime?: number,
): void {
  if (typeof index === "number") {
    const previous = blocks[index];
    if (kind === "reasoning") {
      const startedAtMs =
        previous?.kind === "reasoning" && typeof previous.startedAtMs === "number"
          ? previous.startedAtMs
          : eventTime;
      const durationMs =
        typeof startedAtMs === "number" && typeof eventTime === "number"
          ? Math.max(0, eventTime - startedAtMs)
          : previous?.kind === "reasoning"
            ? previous.durationMs
            : undefined;
      blocks[index] = makeReasoningBlock(
        (previous?.kind === "reasoning" ? previous.text : "") + text,
        startedAtMs,
        durationMs,
      );
    } else {
      blocks[index] = { kind: "text", text: (previous?.kind === "text" ? previous.text : "") + text };
    }
    return;
  }
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const previous = blocks[i];
    if (previous?.kind === kind) {
      previous.text += text;
      if (previous.kind === "reasoning" && typeof eventTime === "number") {
        if (typeof previous.startedAtMs !== "number") previous.startedAtMs = eventTime;
        previous.durationMs = Math.max(0, eventTime - previous.startedAtMs);
      }
      return;
    }
  }
  if (kind === "reasoning") {
    blocks.push(
      makeReasoningBlock(text, eventTime, typeof eventTime === "number" ? 0 : undefined),
    );
  } else {
    blocks.push({ kind: "text", text });
  }
}

function applyAssistantChunk(
  blocks: (AssistantBlock | undefined)[],
  chunk: Record<string, unknown>,
  eventTime?: number,
): { callId: string; name: string; argsRaw: string } | null {
  const type = String(chunk.type ?? "");
  const index = typeof chunk.index === "number" ? chunk.index : undefined;
  const text = typeof chunk.text === "string" ? chunk.text : typeof chunk.thinking === "string" ? chunk.thinking : "";
  if (type === "block-start") {
    const blockType = String(chunk.blockType ?? "");
    const at = index ?? blocks.length;
    if (isReasoningKind(blockType)) {
      blocks[at] = makeReasoningBlock("", eventTime, typeof eventTime === "number" ? 0 : undefined);
    } else if (blockType === "text") {
      blocks[at] = { kind: "text", text: "" };
    }
    return null;
  }
  if (type === "text-delta" || type === "text") {
    writeTextBlock(blocks, "text", text, index, eventTime);
    return null;
  }
  if (isReasoningKind(type.replace(/-delta$/, ""))) {
    writeTextBlock(blocks, "reasoning", text, index, eventTime);
    return null;
  }
  if (type === "tool-call-delta") {
    const callId = String(chunk.id ?? chunk.callId ?? "");
    const name = typeof chunk.name === "string" ? chunk.name : "";
    const delta = typeof chunk.argumentsDelta === "string" ? chunk.argumentsDelta : "";
    return { callId, name, argsRaw: delta };
  }
  if (type === "block-end") {
    const block = asRecord(chunk.block);
    const blockType = String(block.type ?? block.kind ?? "");
    const at = index ?? blocks.length;
    if (isReasoningKind(blockType)) {
      const prev = blocks[at];
      const startedAtMs = prev?.kind === "reasoning" ? prev.startedAtMs : undefined;
      const durationMs =
        typeof startedAtMs === "number" && typeof eventTime === "number"
          ? Math.max(0, eventTime - startedAtMs)
          : prev?.kind === "reasoning"
            ? prev.durationMs
            : undefined;
      const thought = typeof block.text === "string" ? block.text : block.thinking;
      blocks[at] = makeReasoningBlock(typeof thought === "string" ? thought : "", startedAtMs, durationMs);
    } else if (blockType === "text") {
      blocks[at] = { kind: "text", text: typeof block.text === "string" ? block.text : "" };
    }
  }
  return null;
}

function assistantBlocksFromMessage(data: Record<string, unknown>): AssistantBlock[] {
  const content = nestedMessage(data).content ?? data.content;
  const blocks: AssistantBlock[] = [];
  if (Array.isArray(content)) {
    for (const item of content) {
      const row = asRecord(item);
      const type = String(row.type ?? row.kind ?? "");
      const text = typeof row.text === "string" ? row.text : "";
      if (isReasoningKind(type)) {
        blocks.push({ kind: "reasoning", text: text || (typeof row.thinking === "string" ? row.thinking : "") });
      } else if (type === "text" || text) blocks.push({ kind: "text", text });
    }
  }
  if (blocks.length === 0) {
    const text = textOf(data);
    if (text) blocks.push({ kind: "text", text });
  }
  return blocks;
}

function mergeAssistantBlocks(
  fromMessage: AssistantBlock[],
  fromPending: AssistantBlock[],
  messageTime?: number,
): AssistantBlock[] {
  const pendingReasoning = fromPending.filter(
    (block): block is Extract<AssistantBlock, { kind: "reasoning" }> =>
      block.kind === "reasoning" && Boolean(block.text.trim()),
  );
  const finalizeTiming = (
    block: Extract<AssistantBlock, { kind: "reasoning" }>,
    fallback?: Extract<AssistantBlock, { kind: "reasoning" }>,
  ): Extract<AssistantBlock, { kind: "reasoning" }> => {
    const startedAtMs = block.startedAtMs ?? fallback?.startedAtMs;
    const durationMs =
      block.durationMs && block.durationMs > 0
        ? block.durationMs
        : fallback?.durationMs && fallback.durationMs > 0
          ? fallback.durationMs
          : typeof startedAtMs === "number" && typeof messageTime === "number"
            ? Math.max(0, messageTime - startedAtMs)
            : fallback?.durationMs ?? block.durationMs;
    return makeReasoningBlock(block.text, startedAtMs, durationMs);
  };

  const hasReasoning = fromMessage.some((block) => block.kind === "reasoning" && block.text.trim());
  if (hasReasoning) {
    let rIdx = 0;
    return fromMessage.map((block) => {
      if (block.kind !== "reasoning") return block;
      const timing = pendingReasoning[rIdx++];
      return finalizeTiming(block, timing);
    });
  }
  if (!pendingReasoning.length) return fromMessage;
  return [...pendingReasoning.map((b) => finalizeTiming(b)), ...fromMessage];
}

function endInterrupted(data: Record<string, unknown>): boolean {
  const reason = asRecord(data.reason);
  const kind = String(reason.kind ?? data.kind ?? "");
  return kind === "cancelled" || kind === "aborted" || kind === "interrupted" || kind === "error";
}

function readableTurnError(data: Record<string, unknown>): string {
  const reason = asRecord(data.reason);
  const err = asRecord(reason.error);
  const code = String(err.code ?? reason.code ?? "");
  const message = String(err.message ?? reason.message ?? data.message ?? "");
  const combined = `${code} ${message}`.trim();
  const lowered = combined.toLowerCase();
  if (
    lowered.includes("arrearage")
    || lowered.includes("out_of_service")
    || (lowered.includes("insufficient") && (lowered.includes("balance") || lowered.includes("quota") || lowered.includes("credit")))
    || lowered.includes("allocationquota")
    || combined.includes("余额不足")
    || combined.includes("欠费")
    || code === "QUOTA"
  ) {
    return "模型额度不足或账号欠费，请充值或切换其他可用模型。";
  }
  return combined || "模型调用失败";
}

export function projectTranscript(events: DshEvent[]): {
  items: TranscriptItem[];
  running: boolean;
  turnMeta: Record<string, TurnTimingMeta>;
} {
  const items: TranscriptItem[] = [];
  const tools = new Map<string, Extract<TranscriptItem, { kind: "tool" }>>();
  const pending = new Map<string, (AssistantBlock | undefined)[]>();
  const finalized = new Set<string>();
  const interrupted = new Set<string>();
  const turnTiming = new Map<string, { startMs: number | null; endMs: number | null; toolIds: Set<string> }>();
  let openTurns = 0;

  const ensureTiming = (turnId: string) => {
    let entry = turnTiming.get(turnId);
    if (!entry) {
      entry = { startMs: null, endMs: null, toolIds: new Set() };
      turnTiming.set(turnId, entry);
    }
    return entry;
  };

  const upsertTool = (
    callId: string,
    turnId: string,
    toolName: string,
    argsRaw: string,
  ): Extract<TranscriptItem, { kind: "tool" }> => {
    ensureTiming(turnId).toolIds.add(callId);
    let card = tools.get(callId);
    if (!card) {
      card = {
        kind: "tool",
        key: `tool:${callId}`,
        turnId,
        callId,
        toolName,
        argsRaw,
        output: null,
        state: "running",
      };
      tools.set(callId, card);
      items.push(card);
      return card;
    }
    if (toolName) card.toolName = card.toolName || toolName;
    if (argsRaw) card.argsRaw = card.argsRaw || argsRaw;
    return card;
  };

  for (const event of events) {
    const kind = String(event.type ?? "");
    const data = asRecord(event.data);
    const turnId = turnIdOf(data);
    const eventTime = typeof event.time === "number" && Number.isFinite(event.time) ? event.time : undefined;

    if (eventTime !== undefined && (kind === "turn/start" || kind === "turn/end" || kind === "assistant/chunk" || kind === "assistant/message" || kind === "tool/call" || kind === "tool/result")) {
      const tm = ensureTiming(turnId);
      if (kind === "turn/start" || tm.startMs === null) {
        if (kind === "turn/start" || eventTime < (tm.startMs ?? Infinity)) tm.startMs = eventTime;
      }
      if (kind === "turn/end" || tm.endMs === null || eventTime > tm.endMs) {
        tm.endMs = eventTime;
      }
    }

    if (kind === "turn/start") openTurns += 1;
    if (kind === "turn/end") {
      if (openTurns) openTurns -= 1;
      if (endInterrupted(data)) interrupted.add(turnId);
      const reason = asRecord(data.reason);
      if (String(reason.kind ?? data.kind ?? "") === "error") {
        items.push({
          kind: "system",
          key: `system:${turnId}:error`,
          turnId,
          text: readableTurnError(data),
        });
      }
    }
    if (kind === "user/message") {
      if (isRuntimeContext(data)) continue;
      items.push({ kind: "user", key: `user:${turnId}:${items.length}`, turnId, text: textOf(data) });
    } else if (kind === "assistant/chunk") {
      // Re-open streaming projection for subsequent steps within the same turn
      finalized.delete(turnId);
      const chunk = asRecord(data.chunk);
      const current = pending.get(turnId) ?? [];
      const toolDelta = applyAssistantChunk(current, chunk, eventTime);
      pending.set(turnId, current);
      if (toolDelta?.callId) {
        const card = upsertTool(toolDelta.callId, turnId, toolDelta.name, "");
        if (toolDelta.argsRaw) card.argsRaw += toolDelta.argsRaw;
      }
    } else if (kind === "assistant/message") {
      finalized.add(turnId);
      const fromPending = compactBlocks(pending.get(turnId) ?? []);
      pending.delete(turnId);
      const blocks = mergeAssistantBlocks(assistantBlocksFromMessage(data), fromPending, eventTime);
      if (blocks.some((block) => block.text.trim())) {
        // A turn emits one assistant/message before a tool call and another
        // after it, so the key needs a position: on turnId alone React sees a
        // duplicate and drops one of the two bubbles.
        items.push({
          kind: "assistant",
          key: `assistant:${turnId}:${items.length}`,
          turnId,
          blocks,
          streaming: false,
          interrupted: interrupted.has(turnId),
        });
      }
    } else if (kind === "tool/call") {
      const callId = callIdOf(data);
      if (!callId) continue;
      upsertTool(callId, turnId, toolNameOf(data), argsRawOf(data));
    } else if (kind === "tool/result") {
      const callId = callIdOf(data);
      if (!callId) continue;
      const card = upsertTool(callId, turnId, toolNameOf(data), argsRawOf(data));
      card.output = resultTextOf(data);
      card.state = resolveToolCardState(card.output, isError(data));
    }
  }

  for (const [turnId, pendingBlocks] of pending) {
    if (finalized.has(turnId)) continue;
    const blocks = compactBlocks(pendingBlocks).filter((block) => block.text.trim());
    if (!blocks.length) continue;
    items.push({
      kind: "assistant",
      key: `assistant:${turnId}:stream`,
      turnId,
      blocks,
      streaming: !interrupted.has(turnId),
      interrupted: interrupted.has(turnId),
    });
  }

  const turnMeta: Record<string, TurnTimingMeta> = {};
  for (const [turnId, tm] of turnTiming.entries()) {
    turnMeta[turnId] = {
      startMs: tm.startMs,
      endMs: tm.endMs,
      durationMs:
        tm.startMs !== null && tm.endMs !== null && tm.endMs >= tm.startMs
          ? tm.endMs - tm.startMs
          : null,
      toolCount: tm.toolIds.size,
    };
  }

  return { items, running: openTurns > 0, turnMeta };
}

/** Formal sheet numbers ("06/33") by drawing_id, as the session's review tool results state them. */
export function sheetNumbersFromEvents(events: readonly DshEvent[]): Record<string, string> {
  const numbers: Record<string, string> = {};
  for (const event of events) {
    if (String(event.type ?? "") !== "tool/result") continue;
    const text = resultTextOf(asRecord(event.data));
    if (!text.includes("drawing_number")) continue;
    for (const [drawingId, number] of sheetNumbersFromEnvelope(parseToolEnvelope(text))) numbers[drawingId] = number;
  }
  return numbers;
}

export function appendMuxEvent(events: DshEvent[], incoming: DshEvent): DshEvent[] {
  const seq = incoming.seq;
  if (typeof seq === "number") {
    if (events.some((item) => item.seq === seq)) return events;
  }
  return [...events, incoming];
}
