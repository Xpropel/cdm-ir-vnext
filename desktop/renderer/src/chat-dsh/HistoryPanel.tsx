import { useEffect } from "react";
import type { SessionSummary } from "../api/bridge";
import { loadSessions, openHistorySession, startNewChat, useApp } from "../state/store";
import { titleWithoutInjectedContext } from "./injectedContext";

const FIXTURE_SESSIONS: SessionSummary[] = [
  {
    session_id: "fixture-s01",
    project_id: "demo",
    drawing_id: "S01",
    region_id: null,
    title: "打开 S01",
    first_message: "打开S01",
    created_at: "2026-08-22T07:00:00Z",
    updated_at: "2026-08-22T07:10:00Z",
    provider: "scripted",
    kind: "chat",
    status: "idle",
    turn_count: 3,
  },
  {
    session_id: "fixture-chat",
    project_id: "demo",
    drawing_id: "S01",
    region_id: null,
    title: "纯聊天",
    first_message: "你好",
    created_at: "2026-08-22T06:20:00Z",
    updated_at: "2026-08-22T06:22:00Z",
    provider: "scripted",
    kind: "chat",
    status: "idle",
    turn_count: 1,
  },
];

function wantsChatRewriteFixture(): boolean {
  return new URLSearchParams(window.location.search).get("fixture") === "chat-rewrite";
}

function formatWhen(value: string | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function HistoryPanel({
  onClose,
  onNavigated,
}: {
  onClose?: () => void;
  onNavigated?: () => void;
} = {}) {
  const { sessions, sessionsLoading, sessionsError, sessionId, projectId } = useApp();
  useEffect(() => {
    if (wantsChatRewriteFixture()) return;
    void loadSessions(projectId);
  }, [projectId]);
  const rows = sessions.length > 0 ? sessions : wantsChatRewriteFixture() ? FIXTURE_SESSIONS : sessions;
  const error = wantsChatRewriteFixture() ? null : sessionsError;
  const loading = wantsChatRewriteFixture() ? false : sessionsLoading;

  return (
    <div className="cdm-history">
      <header className="cdm-panel-head">
        <span>历史会话</span>
        <div className="cdm-history-actions">
          <button
            type="button"
            className="cdm-history-new"
            onClick={() => {
              void startNewChat().finally(() => onNavigated?.());
            }}
          >
            新对话
          </button>
          {onClose ? (
            <button type="button" className="cdm-history-close" aria-label="关闭历史会话" onClick={onClose}>
              关闭
            </button>
          ) : null}
        </div>
      </header>
      {error ? (
        <div className="cdm-history-empty">
          <p>{error}</p>
          <button type="button" className="cdm-history-retry" onClick={() => void loadSessions()}>
            重试
          </button>
        </div>
      ) : null}
      {loading && rows.length === 0 && !error ? (
        <div className="cdm-history-empty">正在加载…</div>
      ) : null}
      {!loading && !error && rows.length === 0 ? (
        <div className="cdm-history-empty">
          <p>暂无会话</p>
          <button type="button" className="cdm-history-retry" onClick={() => void loadSessions()}>
            重试
          </button>
        </div>
      ) : null}
      <ul className="cdm-history-list">
        {rows.map((item) => (
          <li key={item.session_id}>
            <button
              type="button"
              className="cdm-history-item"
              data-active={item.session_id === sessionId}
              onClick={() => {
                void openHistorySession(item).finally(() => onNavigated?.());
              }}
            >
              <strong>{titleWithoutInjectedContext(item.title) || "未命名"}</strong>
              <small>
                {item.project_id} · {formatWhen(item.created_at)}
              </small>
              <code>{item.session_id}</code>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
