import { useEffect, useRef, useState } from "react";
import type { TranscriptItem } from "./project";
import { distanceFromBottom, pinFromDistance, shouldFollowScroll } from "./scrollFollow";
import { t } from "./t";
import { UserBubble } from "./UserBubble";
import { AssistantMarkdown } from "./vendor/conversation/AssistantMarkdown";
import flow from "./vendor/conversation/ChatView.module.css";
import { GenericToolCard } from "./vendor/tool/GenericToolCard";

function ToBottomIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M4 6.5 8 10.5 12 6.5"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function DshTranscript({ items, running }: { items: TranscriptItem[]; running: boolean }) {
  const endRef = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(true);
  const [showToBottom, setShowToBottom] = useState(false);

  const scrollParent = (): HTMLElement | null => {
    const end = endRef.current;
    if (!end) return null;
    return end.closest("[data-conversation-scroll]") as HTMLElement | null;
  };

  const syncPin = (): void => {
    const el = scrollParent();
    if (!el) return;
    const pinned = pinFromDistance(distanceFromBottom(el));
    pinnedRef.current = pinned;
    setShowToBottom(!pinned);
  };

  useEffect(() => {
    const el = scrollParent();
    if (!el) return;
    const onScroll = (): void => syncPin();
    el.addEventListener("scroll", onScroll, { passive: true });
    syncPin();
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    if (!shouldFollowScroll(pinnedRef.current)) return;
    endRef.current?.scrollIntoView({ block: "end" });
  }, [items, running]);

  const jumpToBottom = (): void => {
    pinnedRef.current = true;
    setShowToBottom(false);
    endRef.current?.scrollIntoView({ block: "end" });
  };

  return (
    <div className={flow.root}>
      <div className={flow.column} data-dsh-transcript="">
        {items.map((item) => {
          if (item.kind === "user") {
            return (
              <div key={item.key} className={flow.flowItem} data-chat-anchor-key={item.key}>
                <UserBubble text={item.text} />
              </div>
            );
          }
          if (item.kind === "assistant") {
            return (
              <div key={item.key} className={flow.flowItem} data-chat-anchor-key={item.key}>
                <AssistantMarkdown
                  blocks={item.blocks}
                  streaming={item.streaming}
                  interrupted={item.interrupted}
                  t={t}
                />
              </div>
            );
          }
          if (item.kind === "system") {
            return (
              <div key={item.key} className="dsh-chat-error" data-chat-anchor-key={item.key}>
                {item.text}
              </div>
            );
          }
          if (item.kind === "tool") {
            return (
              <div
                key={item.key}
                className={flow.flowItem}
                data-chat-anchor-key={item.key}
                data-dsh-tool={item.toolName}
                data-envelope-status={item.state}
              >
                <GenericToolCard
                  toolName={item.toolName}
                  argsRaw={item.argsRaw}
                  output={item.output}
                  state={item.state}
                  t={t}
                />
              </div>
            );
          }
          return null;
        })}
        {running ? <div className={flow.turnStatus}>{t("row.running")}</div> : null}
        <div ref={endRef} />
      </div>
      {showToBottom ? (
        <div className={flow.toBottomSlot}>
          <button type="button" className={flow.toBottom} onClick={jumpToBottom} aria-label={t("chat.toBottom")}>
            <ToBottomIcon />
          </button>
        </div>
      ) : null}
    </div>
  );
}
