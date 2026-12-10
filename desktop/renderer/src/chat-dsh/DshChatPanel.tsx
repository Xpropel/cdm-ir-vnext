import { useEffect, useMemo } from "react";
import type { ChatItem } from "../api/bridge";
import { SKILL_PRESETS, setSkillPreset, useApp, type SkillPresetId } from "../state/store";
import { DshComposer } from "./DshComposer";
import { DshTranscript } from "./DshTranscript";
import { HistoryFab } from "./HistoryFab";
import { projectTranscript, type TranscriptItem } from "./project";
import { t } from "./t";
import "./vendor/theme/base.css";
import "./vendor/theme/design-platform.css";
import "./vendor/theme/gradient-shadow-text.css";
import "./vendor/theme/scrollbar.css";
import rootCss from "./vendor/conversation/ConversationRoot.module.css";
import selectCss from "./vendor/conversation/InputBar.module.css";
import "./drawer.css";

function syncDshTheme(theme: "dark" | "light"): void {
  document.body.toggleAttribute("data-ds-dark-theme", theme === "dark");
}

function withOptimisticUser(items: TranscriptItem[], chatItems: ChatItem[]): TranscriptItem[] {
  const pending = [...chatItems].reverse().find((item) => item.kind === "user");
  if (!pending || pending.kind !== "user") return items;
  if (items.some((item) => item.kind === "user" && item.text === pending.text)) return items;
  return [
    ...items,
    { kind: "user", key: `user:pending:${pending.turn_id}`, turnId: pending.turn_id, text: pending.text },
  ];
}

export function DshChatPanel() {
  const { sessionId, sessionStatus, theme, skillPreset, chatError, loadError, dshEvents, chatItems, sending } = useApp();

  useEffect(() => {
    syncDshTheme(theme);
  }, [theme]);

  const projected = useMemo(() => projectTranscript(dshEvents), [dshEvents]);
  const items = useMemo(
    () => withOptimisticUser(projected.items, chatItems),
    [projected.items, chatItems],
  );
  const running = projected.running || sessionStatus === "running" || sending;
  const hero = !sessionId || items.length === 0;

  return (
    <div className="dsh-chat-root" data-dsh-chat="" data-theme={theme} data-session-id={sessionId ?? ""}>
      <div className={rootCss.root} data-phase={hero ? "hero" : "active"}>
        <header className={rootCss.header}>
          <div className={rootCss.titleRow}>
            <select
              className={selectCss.select}
              aria-label="技能预设"
              value={skillPreset}
              onChange={(event) => setSkillPreset(event.target.value as SkillPresetId)}
            >
              {(Object.keys(SKILL_PRESETS) as SkillPresetId[]).map((id) => (
                <option key={id} value={id}>
                  {SKILL_PRESETS[id].label}
                </option>
              ))}
            </select>
          </div>
        </header>
        {chatError ? <div className="dsh-chat-error">{chatError}</div> : null}
        {loadError ? <div className="dsh-chat-error">{loadError}</div> : null}
        <div className={`${rootCss.scrollBody} dsh-chat-scroll`} data-conversation-scroll="">
          {hero && items.length === 0 ? (
            <div className="dsh-chat-hero">{t("placeholder.hero")}</div>
          ) : (
            <DshTranscript
              key={sessionId ?? "empty"}
              items={items}
              turnMeta={projected.turnMeta}
              running={running}
            />
          )}
        </div>
        <div className={`${rootCss.composerSeat} dsh-chat-composer`} data-composer-seat="">
          <div className={rootCss.composerStack}>
            <DshComposer hero={hero} />
          </div>
        </div>
      </div>
      <HistoryFab />
    </div>
  );
}
