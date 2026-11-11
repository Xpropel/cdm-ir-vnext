/**
 * What an action does to the live conversation: the session id, its
 * transcript, the poll that follows a running turn, and an in-flight send.
 *
 * The conversation belongs to the project, not to the sheet on screen: each
 * turn the bridge reads the drawing from the posted ui/state snapshot and only
 * falls back to the session's creation drawing when there is none. So nothing
 * that changes what the canvas shows ends it — not the agent's show_sheet or
 * reveal_findings, not finding navigation, not the file tree or the region
 * buttons. 「新对话」 and opening a history session replace the conversation by
 * definition (startNewChat / openHistorySession).
 */
export type ConversationAction =
  /** The canvas shows another sheet, working set or the full sheet, whoever asked. */
  | { kind: "view" }
  | { kind: "skill_preset" }
  | {
      kind: "project";
      from: string;
      to: string;
      /** Opening a history session adopts that session's project; the session must survive it. */
      restoringHistory: boolean;
    };

export type ConversationEffect = "keep" | "reset";

export function conversationEffect(action: ConversationAction): ConversationEffect {
  switch (action.kind) {
    case "view":
      return "keep";
    case "skill_preset":
      return "reset";
    case "project":
      return action.from !== action.to && !action.restoringHistory ? "reset" : "keep";
  }
}
