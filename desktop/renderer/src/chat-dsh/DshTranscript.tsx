import { Fragment, memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  openAnnotatedPlanPreview,
  openSheetByDrawingId,
  prefetchSheetViews,
  useApp,
} from "../state/store";
import type { AssistantBlock, TranscriptItem, TurnTimingMeta } from "./project";
import { distanceFromBottom, pinFromDistance, shouldFollowScroll } from "./scrollFollow";
import { t } from "./t";
import {
  collectTurnDeliverables,
  stripInternalArtifactPaths,
  type TurnDeliverables,
} from "./turnDeliverables";
import { formatDurationShort } from "./useSmoothStreamText";
import { UserBubble } from "./UserBubble";
import { AssistantMarkdownMemo as AssistantMarkdown } from "./vendor/conversation/AssistantMarkdown";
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

function SheetJumpIcon() {
  return (
    <svg className="dsh-deliverable-sheet-icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.4" stroke="currentColor" strokeWidth="1.3" />
      <path d="M5 6.2h6M5 9.2h3.6M10.4 9.2h.8" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
    </svg>
  );
}

function TurnDeliverablesBlock({ deliverables }: { deliverables: TurnDeliverables }) {
  const { sheets, sheetNumbers, drawingId, tab } = useApp();

  // Silently pre-warm render PNG, hit-index, and findings for every clickable sheet in this card
  useEffect(() => {
    const ids = deliverables.sheets.map((item) => item.drawingId);
    if (ids.length) prefetchSheetViews(ids);
  }, [deliverables.sheets]);

  const sheetById = useMemo(() => {
    const map = new Map<string, { number: string | null; title: string | null }>();
    for (const s of sheets) {
      map.set(s.drawing_id, {
        number: s.title_block_drawing_number || sheetNumbers[s.drawing_id] || null,
        title: s.title || null,
      });
    }
    return map;
  }, [sheets, sheetNumbers]);

  return (
    <section className="dsh-turn-deliverables" aria-label="本轮标注与产出">
      <div className="dsh-turn-deliverables-head">本轮标注与产出</div>
      {deliverables.sheets.length > 0 ? (
        <div className="dsh-deliverables-group">
          {deliverables.sheets.map((item) => {
            const meta = sheetById.get(item.drawingId);
            const num = item.drawingNumber || meta?.number || sheetNumbers[item.drawingId] || "";
            const title = item.drawingTitle || meta?.title || "";
            const displayLabel = [num, title].filter(Boolean).join(" ") || item.drawingId;
            const statusText = item.revealed
              ? item.findingCount > 0
                ? `已标出 ${item.findingCount} 处`
                : "已标出"
              : item.findingCount > 0
                ? `${item.findingCount} 处问题`
                : "已查看";
            const active = tab === "2d" && drawingId === item.drawingId;
            return (
              <button
                key={item.drawingId}
                type="button"
                className="dsh-deliverable-row"
                data-kind="sheet"
                data-active={active ? "true" : undefined}
                title={`点击跳转到 2D 图纸：${displayLabel}`}
                onClick={() =>
                  void openSheetByDrawingId(item.drawingId, {
                    revealFindings: item.revealed || item.findingCount > 0,
                  })
                }
              >
                <SheetJumpIcon />
                <span className="dsh-deliverable-label">{displayLabel}</span>
                <span className="dsh-deliverable-meta">{statusText}</span>
                <span className="dsh-deliverable-arrow" aria-hidden="true">→</span>
              </button>
            );
          })}
        </div>
      ) : null}
      {deliverables.docs.length > 0 ? (
        <div className="dsh-deliverables-group">
          {deliverables.docs.map((doc) => (
            <button
              key={doc.storedName}
              type="button"
              className="dsh-deliverable-row"
              data-kind="doc"
              title={`点击在软件内打开批注版文档：${doc.storedName}`}
              onClick={() => void openAnnotatedPlanPreview(doc.storedName, doc.title)}
            >
              <span className="cdm-word-app-icon" aria-hidden="true">W</span>
              <span className="dsh-deliverable-label">{doc.title}</span>
              <span className="dsh-deliverable-meta">
                {doc.annotationCount > 0 ? `${doc.annotationCount} 条批注` : "批注版"}
              </span>
              <span className="dsh-deliverable-arrow" aria-hidden="true">→</span>
            </button>
          ))}
        </div>
      ) : null}
    </section>
  );
}

type WorkTraceEntry =
  | Extract<TranscriptItem, { kind: "tool" }>
  | Extract<TranscriptItem, { kind: "assistant" }>;

function sanitizeAssistantBlocks(blocks: readonly AssistantBlock[]): AssistantBlock[] {
  return blocks.map((block) =>
    block.kind === "text" ? { ...block, text: stripInternalArtifactPaths(block.text) } : block,
  );
}

function renderWorkEntry(entry: WorkTraceEntry): ReactNode {
  if (entry.kind === "tool") {
    return (
      <div
        key={entry.key}
        className={flow.flowItem}
        data-chat-anchor-key={entry.key}
        data-dsh-tool={entry.toolName}
        data-envelope-status={entry.state}
      >
        <GenericToolCard
          toolName={entry.toolName}
          argsRaw={entry.argsRaw}
          output={entry.output}
          state={entry.state}
          t={t}
        />
      </div>
    );
  }
  return (
    <div key={entry.key} className={flow.flowItem} data-chat-anchor-key={entry.key}>
      <AssistantMarkdown
        blocks={sanitizeAssistantBlocks(entry.blocks)}
        streaming={false}
        interrupted={entry.interrupted}
        t={t}
      />
    </div>
  );
}

function TurnWorkSummary({
  workEntries,
  meta,
}: {
  workEntries: readonly WorkTraceEntry[];
  meta?: TurnTimingMeta;
}) {
  const [expanded, setExpanded] = useState(false);

  const toolCount = useMemo(
    () => workEntries.filter((entry) => entry.kind === "tool").length,
    [workEntries],
  );

  const reasoningDurationMs = useMemo(() => {
    let sum = 0;
    let hasAny = false;
    for (const entry of workEntries) {
      if (entry.kind !== "assistant") continue;
      for (const block of entry.blocks) {
        if (block.kind === "reasoning" && typeof block.durationMs === "number") {
          sum += block.durationMs;
          hasAny = true;
        }
      }
    }
    return hasAny ? sum : null;
  }, [workEntries]);

  const hasTools = toolCount > 0 || (meta?.toolCount ?? 0) > 0;
  const elapsedMs = hasTools
    ? meta?.durationMs ?? reasoningDurationMs
    : reasoningDurationMs ?? meta?.durationMs ?? null;
  const dur = formatDurationShort(elapsedMs);
  const label = hasTools
    ? dur
      ? `Worked for ${dur}`
      : "Worked"
    : dur
      ? `Thought for ${dur}`
      : "Thought";

  return (
    <div className="dsh-work-summary" data-expanded={expanded ? "true" : "false"}>
      <button
        type="button"
        className="dsh-work-summary-btn"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        title={expanded ? "收起思考与工具调用过程" : "展开查看思考与工具调用过程"}
      >
        <span className="dsh-work-summary-label">{label}</span>
        <span className="dsh-work-summary-chevron" aria-hidden="true">›</span>
      </button>
      {expanded ? (
        <div className="dsh-work-summary-body">
          {workEntries.map(renderWorkEntry)}
        </div>
      ) : null}
    </div>
  );
}

export const DshTranscript = memo(function DshTranscript({
  items,
  turnMeta,
  running,
}: {
  items: TranscriptItem[];
  turnMeta?: Record<string, TurnTimingMeta>;
  running: boolean;
}) {
  const endRef = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(true);
  const [showToBottom, setShowToBottom] = useState(false);

  const deliverables = useMemo(
    () => collectTurnDeliverables(items, running),
    [items, running],
  );

  const turnGroups = useMemo(() => {
    const groups: { turnId: string; items: TranscriptItem[] }[] = [];
    for (const item of items) {
      const last = groups[groups.length - 1];
      if (last && last.turnId === item.turnId) {
        last.items.push(item);
      } else {
        groups.push({ turnId: item.turnId, items: [item] });
      }
    }
    return groups;
  }, [items]);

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

  const lastGroup = turnGroups.length > 0 ? turnGroups[turnGroups.length - 1] : null;
  const lastTurnId = lastGroup ? lastGroup.turnId : null;
  const lastItem = items.length > 0 ? items[items.length - 1] : null;
  const tailIsActiveStream =
    lastItem?.kind === "assistant" &&
    lastItem.streaming &&
    lastItem.blocks.some((b) => b.text.trim().length > 0);
  const hasRunningTool = Boolean(
    lastGroup?.items.some((item) => item.kind === "tool" && item.state === "running"),
  );
  const liveStatusLabel = hasRunningTool ? "Working..." : "Planning next moves...";

  return (
    <div className={flow.root}>
      <div className={flow.column} data-dsh-transcript="">
        {turnGroups.map((group) => {
          const isTurnRunning =
            (running && group.turnId === lastTurnId) ||
            group.items.some(
              (item) =>
                (item.kind === "assistant" && item.streaming) ||
                (item.kind === "tool" && item.state === "running"),
            );
          const turnDeliverables = !isTurnRunning
            ? deliverables.byTurnId.get(group.turnId) ?? null
            : null;

          if (isTurnRunning) {
            return (
              <Fragment key={group.turnId}>
                {group.items.map((item) => {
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
                          blocks={sanitizeAssistantBlocks(item.blocks)}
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
                })}
              </Fragment>
            );
          }

          // Completed turn: collapse intermediate reasoning + tool calls into one quiet
          // "Worked for Xm Ys" / "Thought for Xs" line right above the final closing answer.
          let finalAssistantIdx = -1;
          for (let i = group.items.length - 1; i >= 0; i--) {
            const candidate = group.items[i];
            if (
              candidate.kind === "assistant" &&
              candidate.blocks.some((b) => b.kind === "text" && b.text.trim())
            ) {
              finalAssistantIdx = i;
              break;
            }
          }

          const userItems: Extract<TranscriptItem, { kind: "user" }>[] = [];
          const systemItems: Extract<TranscriptItem, { kind: "system" }>[] = [];
          const workEntries: WorkTraceEntry[] = [];
          let finalAnswer: {
            key: string;
            blocks: AssistantBlock[];
            interrupted: boolean;
          } | null = null;

          for (let idx = 0; idx < group.items.length; idx++) {
            const item = group.items[idx];
            if (item.kind === "user") {
              userItems.push(item);
              continue;
            }
            if (item.kind === "system") {
              systemItems.push(item);
              continue;
            }
            if (item.kind === "tool") {
              workEntries.push(item);
              continue;
            }
            if (idx === finalAssistantIdx) {
              const reasoningBlocks = item.blocks.filter(
                (b) => b.kind === "reasoning" && b.text.trim(),
              );
              const textBlocks = sanitizeAssistantBlocks(
                item.blocks.filter((b) => b.kind === "text" && b.text.trim()),
              );
              if (reasoningBlocks.length > 0) {
                workEntries.push({
                  ...item,
                  key: `${item.key}:reasoning`,
                  blocks: reasoningBlocks,
                });
              }
              if (textBlocks.length > 0 || item.interrupted) {
                finalAnswer = {
                  key: item.key,
                  blocks: textBlocks,
                  interrupted: item.interrupted,
                };
              }
              continue;
            }
            workEntries.push(item);
          }

          return (
            <Fragment key={group.turnId}>
              {userItems.map((u) => (
                <div key={u.key} className={flow.flowItem} data-chat-anchor-key={u.key}>
                  <UserBubble text={u.text} />
                </div>
              ))}
              {workEntries.length > 0 ? (
                <div className={flow.flowItem} data-turn-work={group.turnId}>
                  <TurnWorkSummary workEntries={workEntries} meta={turnMeta?.[group.turnId]} />
                </div>
              ) : null}
              {finalAnswer ? (
                <div
                  key={finalAnswer.key}
                  className={flow.flowItem}
                  data-chat-anchor-key={finalAnswer.key}
                >
                  <AssistantMarkdown
                    blocks={finalAnswer.blocks}
                    streaming={false}
                    interrupted={finalAnswer.interrupted}
                    t={t}
                  />
                </div>
              ) : null}
              {systemItems.map((sys) => (
                <div key={sys.key} className="dsh-chat-error" data-chat-anchor-key={sys.key}>
                  {sys.text}
                </div>
              ))}
              {turnDeliverables ? (
                <div className={flow.flowItem} data-turn-deliverables={group.turnId}>
                  <TurnDeliverablesBlock deliverables={turnDeliverables} />
                </div>
              ) : null}
            </Fragment>
          );
        })}
        {running && !tailIsActiveStream ? (
          <div className="dsh-thinking-status" role="status" aria-live="polite">
            <span className="dsh-thinking-shimmer">{liveStatusLabel}</span>
          </div>
        ) : null}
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
});
