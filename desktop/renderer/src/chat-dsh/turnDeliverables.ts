import { canonicalCapabilityId, parseToolEnvelope } from "./envelopeView";
import type { TranscriptItem } from "./project";

export type TurnSheetDeliverable = {
  drawingId: string;
  drawingNumber: string | null;
  drawingTitle: string | null;
  findingCount: number;
  revealed: boolean;
  shown: boolean;
};

export type TurnDocDeliverable = {
  storedName: string;
  title: string;
  annotationCount: number;
};

export type TurnDeliverables = {
  turnId: string;
  sheets: TurnSheetDeliverable[];
  docs: TurnDocDeliverable[];
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function tryParseJson(raw: string | null | undefined): Record<string, unknown> | null {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return null;
  try {
    const parsed = JSON.parse(trimmed);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    const start = trimmed.indexOf("{");
    const end = trimmed.lastIndexOf("}");
    if (start >= 0 && end > start) {
      try {
        const parsed = JSON.parse(trimmed.slice(start, end + 1));
        return parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : null;
      } catch {
        return null;
      }
    }
    return null;
  }
}

function cleanText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function parseEnvelopeData(output: string | null | undefined): {
  ok: boolean;
  capabilityId: string;
  data: Record<string, unknown>;
} | null {
  if (!output) return null;
  const parsed = parseToolEnvelope(output);
  if (parsed) {
    return {
      ok: parsed.status === "ok",
      capabilityId: parsed.capabilityId,
      data: parsed.data ?? {},
    };
  }
  const raw = tryParseJson(output);
  if (!raw) return null;
  const ok = raw.ok !== false && raw.status !== "error";
  const cap = canonicalCapabilityId(cleanText(raw.capability_id));
  const data = asRecord(raw.data && typeof raw.data === "object" ? raw.data : raw);
  return { ok, capabilityId: cap, data };
}

// Strictly linear O(N) filename matcher (disjoint character classes, zero nested quantifiers)
// Matches e.g. `混凝土工程施工方案（模型审查批注版-29ca3779）.docx` without catastrophic backtracking.
const DOCX_SEG = "[^\\s`\\n()（）/]+";
const DOCX_PAREN = "[（(][^()（）\\n]{0,120}[）)]";
const DOCX_NAME = `(?:${DOCX_SEG}(?:${DOCX_PAREN}(?:${DOCX_SEG})?){0,4}|${DOCX_PAREN}(?:${DOCX_SEG})?(?:${DOCX_PAREN}(?:${DOCX_SEG})?){0,3})\\.docx`;
const INTERNAL_PREFIX = "(?:/api/v1/projects/[^\\s`\\n()（）]{1,120}/artifacts/)?plan-annotations/";

const RE_COLON_DOCX = new RegExp(
  `[：:]\\s*\`?(?:${INTERNAL_PREFIX})?${DOCX_NAME}\`?(?:\\s*[（(]\\s*\`?${DOCX_NAME}\`?\\s*[）)])?`,
  "gi",
);
const RE_PAREN_DOCX = new RegExp(
  `\\s*[（(]\\s*\`?(?:${INTERNAL_PREFIX})?${DOCX_NAME}\`?\\s*[）)]`,
  "gi",
);
const RE_MD_LINK_DOCX =
  /\[([^\]\n]{1,200})\]\((?:\/api\/v1\/projects\/[^)\s]{1,120}\/artifacts\/)?plan-annotations\/[^)\s]{1,200}\.docx\)/gi;
const RE_BARE_PREFIX_DOCX = new RegExp(`\`?${INTERNAL_PREFIX}(${DOCX_NAME})\`?`, "gi");
const RE_PUNCT_CLEAN = /[：:]\s*([。；，])/g;
const RE_DOUBLE_PERIOD = /。。+/g;

export function stripInternalArtifactPaths(text: string): string {
  if (!text) return text;
  // Fast O(N) bailout: skip all regex work while streaming normal prose without any .docx path
  if (!/\.docx/i.test(text) && !text.includes("plan-annotations/")) return text;
  let out = text;
  // 1. Remove ": `plan-annotations/xxx.docx`（`xxx.docx`）" or ": `xxx（模型审查批注版-xxxx）.docx`"
  out = out.replace(RE_COLON_DOCX, "");
  // 2. Remove parenthetical internal paths or duplicate .docx filenames like "（`plan-annotations/xxx.docx`）"
  out = out.replace(RE_PAREN_DOCX, "");
  // 3. Replace markdown links pointing to internal plan-annotations URLs with plain label
  out = out.replace(RE_MD_LINK_DOCX, "$1");
  // 4. Strip any remaining bare `plan-annotations/xxx.docx` prefix -> human title
  out = out.replace(RE_BARE_PREFIX_DOCX, (_match, name: string) => `《${name.replace(/\.docx$/i, "")}》`);
  // Clean up accidental punctuation left behind
  out = out.replace(RE_PUNCT_CLEAN, "$1").replace(RE_DOUBLE_PERIOD, "。");
  return out;
}

/**
 * Collects every sheet annotated/displayed and every annotated DOCX generated
 * during each completed turn so the chat UI can append a clickable summary
 * strictly AFTER the model finishes its closing response.
 */
export function collectTurnDeliverables(
  items: readonly TranscriptItem[],
  running: boolean,
): {
  byTurnId: Map<string, TurnDeliverables>;
  lastIndexByTurnId: Map<string, number>;
} {
  const lastIndexByTurnId = new Map<string, number>();
  const streamingTurns = new Set<string>();
  let lastTurnId: string | null = null;

  items.forEach((item, idx) => {
    lastIndexByTurnId.set(item.turnId, idx);
    lastTurnId = item.turnId;
    if (item.kind === "assistant" && item.streaming) {
      streamingTurns.add(item.turnId);
    }
    if (item.kind === "tool" && item.state === "running") {
      streamingTurns.add(item.turnId);
    }
  });

  type MutableTurn = {
    sheets: Map<string, TurnSheetDeliverable & { order: number; recordedIds: Set<string> }>;
    docs: Map<string, TurnDocDeliverable>;
    orderSeq: number;
  };

  const turns = new Map<string, MutableTurn>();
  const ensureTurn = (turnId: string): MutableTurn => {
    let entry = turns.get(turnId);
    if (!entry) {
      entry = { sheets: new Map(), docs: new Map(), orderSeq: 0 };
      turns.set(turnId, entry);
    }
    return entry;
  };

  const upsertSheet = (
    turn: MutableTurn,
    drawingId: string,
    patch: {
      drawingNumber?: string | null;
      drawingTitle?: string | null;
      revealedCount?: number;
      recordedFindingId?: string;
      revealed?: boolean;
      shown?: boolean;
    },
  ) => {
    const id = drawingId.trim();
    if (!id) return;
    let row = turn.sheets.get(id);
    if (!row) {
      row = {
        drawingId: id,
        drawingNumber: null,
        drawingTitle: null,
        findingCount: 0,
        revealed: false,
        shown: false,
        order: turn.orderSeq++,
        recordedIds: new Set(),
      };
      turn.sheets.set(id, row);
    }
    if (patch.drawingNumber && patch.drawingNumber !== id) {
      row.drawingNumber = row.drawingNumber || patch.drawingNumber;
    }
    if (patch.drawingTitle) {
      row.drawingTitle = row.drawingTitle || patch.drawingTitle;
    }
    if (patch.revealed) row.revealed = true;
    if (patch.shown) row.shown = true;
    if (typeof patch.revealedCount === "number" && patch.revealedCount > row.findingCount) {
      row.findingCount = patch.revealedCount;
    }
    if (patch.recordedFindingId) {
      row.recordedIds.add(patch.recordedFindingId);
      if (row.recordedIds.size > row.findingCount) {
        row.findingCount = row.recordedIds.size;
      }
    }
  };

  for (const item of items) {
    if (item.kind !== "tool" || item.state !== "ok") continue;
    const env = parseEnvelopeData(item.output);
    if (!env || !env.ok) continue;

    const cap = canonicalCapabilityId(env.capabilityId || item.toolName);
    const data = env.data;

    if (cap === "plan.annotate_review") {
      const storedName = cleanText(data.stored_name);
      if (!storedName || !storedName.toLowerCase().endsWith(".docx")) continue;
      const countRaw = Number(data.annotation_count ?? 0);
      const annotationCount = Number.isFinite(countRaw) && countRaw > 0 ? Math.round(countRaw) : 0;
      const turn = ensureTurn(item.turnId);
      // Key by source plan (inbox_entry_id or base doc stem) so a revision within the same turn
      // supersedes its earlier intermediate draft instead of listing two copies of the same plan.
      const inboxEntryId = cleanText(data.inbox_entry_id);
      const baseStem = storedName.replace(/（模型审查批注版-[^）]+）\.docx$/i, "").replace(/\.docx$/i, "");
      const docKey = inboxEntryId || baseStem || storedName;
      turn.docs.set(docKey, {
        storedName,
        title: storedName.replace(/\.docx$/i, ""),
        annotationCount,
      });
      continue;
    }

    if (cap === "ui.reveal_findings") {
      const args = tryParseJson(item.argsRaw) ?? {};
      const drawingId = cleanText(data.drawing_id) || cleanText(args.drawing_id);
      if (!drawingId) continue;
      const revealedArr = Array.isArray(data.revealed) ? data.revealed : [];
      const turn = ensureTurn(item.turnId);
      upsertSheet(turn, drawingId, {
        drawingNumber: cleanText(data.drawing_number) || null,
        drawingTitle: cleanText(data.drawing_title) || cleanText(data.resolved_title) || null,
        revealedCount: revealedArr.length,
        revealed: true,
      });
      continue;
    }

    if (cap === "review.findings.record") {
      const recorded = Array.isArray(data.recorded) ? data.recorded : [];
      if (!recorded.length) continue;
      const turn = ensureTurn(item.turnId);
      recorded.forEach((rawRow, rowIdx) => {
        const row = asRecord(rawRow);
        const fid = cleanText(row.finding_id) || `rec:${item.callId}:${rowIdx}`;
        const numbers = asRecord(row.drawing_numbers);
        const ids = Array.isArray(row.drawing_ids) ? row.drawing_ids : [];
        ids.forEach((rawDid) => {
          const did = cleanText(rawDid);
          if (!did) return;
          upsertSheet(turn, did, {
            drawingNumber: cleanText(numbers[did]) || null,
            recordedFindingId: fid,
          });
        });
      });
      continue;
    }

    if (cap === "ui.show_sheet") {
      const args = tryParseJson(item.argsRaw) ?? {};
      const command = asRecord(data.command);
      const drawingId =
        cleanText(command.drawing_id) ||
        cleanText(data.drawing_id) ||
        cleanText(args.drawing_id);
      if (!drawingId) continue;
      const turn = ensureTurn(item.turnId);
      upsertSheet(turn, drawingId, {
        drawingNumber: cleanText(data.drawing_number) || cleanText(command.drawing_number) || null,
        drawingTitle:
          cleanText(data.drawing_title) ||
          cleanText(data.resolved_title) ||
          cleanText(command.resolved_title) ||
          null,
        shown: true,
      });
    }
  }

  const byTurnId = new Map<string, TurnDeliverables>();
  for (const [turnId, entry] of turns.entries()) {
    // Strictly wait until this turn finishes outputting before showing the post-summary card
    if (streamingTurns.has(turnId)) continue;
    if (running && turnId === lastTurnId) continue;

    const sheets = [...entry.sheets.values()]
      .sort((a, b) => {
        if (a.revealed !== b.revealed) return a.revealed ? -1 : 1;
        if (a.shown !== b.shown) return a.shown ? -1 : 1;
        return a.order - b.order;
      })
      .map(({ order: _order, recordedIds: _recordedIds, ...rest }) => rest);
    const docs = [...entry.docs.values()];
    if (!sheets.length && !docs.length) continue;
    byTurnId.set(turnId, { turnId, sheets, docs });
  }

  return { byTurnId, lastIndexByTurnId };
}
