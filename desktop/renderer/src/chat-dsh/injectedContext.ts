export type InjectedContextKind = "plan" | "pick" | "region" | "empty";

export type InjectedContext = { kind: InjectedContextKind; label: string; line: string };

const CONTEXT_KINDS: Readonly<Record<string, { kind: InjectedContextKind; label: string; title: string }>> = {
  当前方案库: { kind: "plan", label: "已附方案库信息", title: "方案库相关提问" },
  当前点选: { kind: "pick", label: "已附点选信息", title: "点选对象提问" },
  当前框选: { kind: "region", label: "已附框选信息", title: "框选范围提问" },
  当前未选中任何对象: { kind: "empty", label: "已附选中状态", title: "未选中对象时的提问" },
};

// Every composed line opens with a marker and then " " or "："
// (pick_context.py, display/pickPayload.ts), so 「（当前框选的这些构件）」 typed
// by the user is not one. Mirrors LEADING_CONTEXT_RE in pick_context.py.
const OPENING = `^（(${Object.keys(CONTEXT_KINDS).join("|")})[ ：]`;
const CONTEXT_OPENING = new RegExp(OPENING);
// One full line; it ends at the line's last ）, since plan titles may carry
// their own parentheses.
const LEADING_CONTEXT = new RegExp(`${OPENING}[^\\n]*）[ \\t]*(?:\\r?\\n|$)`);

/**
 * Splits the context lines prepended to a turn (cdm_ir/vnext/desktop_bridge/pick_context.py,
 * display/pickPayload.ts) from what the user typed. Display only: the model
 * still receives the full text.
 */
export function splitInjectedContext(text: string): { text: string; contexts: InjectedContext[] } {
  const original = String(text ?? "");
  const contexts: InjectedContext[] = [];
  let rest = original;
  for (let match = LEADING_CONTEXT.exec(rest); match; match = LEADING_CONTEXT.exec(rest)) {
    const { kind, label } = CONTEXT_KINDS[match[1]];
    const line = match[0].trim();
    if (!contexts.some((item) => item.kind === kind)) contexts.push({ kind, label, line });
    rest = rest.slice(match[0].length);
  }
  if (!contexts.length || !rest.trim()) return { text: original, contexts: [] };
  return { text: rest, contexts };
}

/** Index of the ） closing the （ at 0, or -1 when the text ends first. */
function closingParen(text: string): number {
  let depth = 0;
  for (let index = 0; index < text.length; index += 1) {
    if (text[index] === "（") depth += 1;
    else if (text[index] === "）" && --depth === 0) return index;
  }
  return -1;
}

/**
 * A session title without the context lines. Titles saved before clip_title
 * (cdm_ir/vnext/desktop_bridge/sessions.py) dropped those lines are the first
 * turn with its line breaks removed and cut to 40 characters, so a context
 * line runs straight into the user's words, or fills the title and is cut
 * before its closing ）. When nothing the user typed survives, the title names
 * the kind of context instead. Mirrors title_without_injected_context in
 * pick_context.py.
 */
export function titleWithoutInjectedContext(title: string): string {
  let rest = String(title ?? "").trim();
  let fallback = "";
  for (let opening = CONTEXT_OPENING.exec(rest); opening; opening = CONTEXT_OPENING.exec(rest)) {
    fallback ||= CONTEXT_KINDS[opening[1]].title;
    // Without a line break, LEADING_CONTEXT would run to a ） the user typed.
    const line = LEADING_CONTEXT.exec(rest)?.[0] ?? "";
    const end = line.endsWith("\n") ? line.length : closingParen(rest) + 1;
    if (end <= 0) return fallback;
    rest = rest.slice(end).trim();
  }
  return rest || fallback;
}
