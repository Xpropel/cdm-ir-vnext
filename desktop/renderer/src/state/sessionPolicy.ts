/**
 * What an action does to the live conversation: the session id, its
 * transcript, the poll that follows a running turn, and an in-flight send.
 *
 * A conversation belongs to one project: the one its session was created in or
 * opened from. Within that project nothing that changes what the canvas shows
 * ends it — not the agent's show_sheet or reveal_findings, not finding
 * navigation, not the file tree or the region buttons; the canvas state is
 * reported through ui/state instead. 「新对话」 and opening a history session
 * replace the conversation by definition (startNewChat / openHistorySession).
 */
export type ConversationAction =
  /** The canvas shows another sheet, working set or the full sheet, whoever asked. */
  | { kind: "view" }
  /** The preset's skills are sent only when a session is created. */
  | { kind: "skill_preset" }
  /** Another project's sheets are adopted; `conversation` is the live conversation's project, null when there is none. */
  | { kind: "project"; conversation: string | null; to: string };

export type ConversationEffect = "keep" | "reset";

export function conversationEffect(action: ConversationAction): ConversationEffect {
  switch (action.kind) {
    case "view":
      return "keep";
    case "skill_preset":
      return "reset";
    case "project":
      return action.conversation !== null && action.conversation !== action.to ? "reset" : "keep";
  }
}
