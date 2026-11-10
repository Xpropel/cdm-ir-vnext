export type InjectedContextKind = "plan" | "pick" | "region" | "empty";

export type InjectedContext = { kind: InjectedContextKind; label: string; line: string };

const CONTEXT_KINDS: Readonly<Record<string, { kind: InjectedContextKind; label: string }>> = {
  当前方案库: { kind: "plan", label: "已附方案库信息" },
  当前点选: { kind: "pick", label: "已附点选信息" },
  当前框选: { kind: "region", label: "已附框选信息" },
  当前未选中任何对象: { kind: "empty", label: "已附选中状态" },
};

// One full line opening with a marker; it ends at the line's last ）, since
// plan titles may carry their own parentheses.
const LEADING_CONTEXT = /^（(当前方案库|当前点选|当前框选|当前未选中任何对象)[^\n]*）[ \t]*(?:\r?\n|$)/;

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
