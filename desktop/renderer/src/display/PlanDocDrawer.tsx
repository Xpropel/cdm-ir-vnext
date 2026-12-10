import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import {
  bridgeAbsoluteUrl,
  type PlanPreviewBlock,
  type PlanPreviewComment,
  type PlanPreviewSegment,
} from "../api/bridge";
import {
  closePlanPreview,
  openSheetByFormalNumber,
  prefetchSheetsByFormalNumbers,
  restorePlanPreview,
  setPlanPreviewActiveComment,
  setPlanPreviewCollapsed,
  useApp,
} from "../state/store";

type ConnectorLine = {
  id: string;
  active: boolean;
  points: string;
};

type CommentsLayout = {
  tops: Record<string, number>;
  minHeight: number;
  connectors: ConnectorLine[];
  ready: boolean;
};

const EMPTY_LAYOUT: CommentsLayout = {
  tops: {},
  minHeight: 0,
  connectors: [],
  ready: false,
};

function WordAppIcon() {
  return (
    <span className="cdm-word-app-icon" aria-hidden="true">
      W
    </span>
  );
}

function renderSegments(
  segments: PlanPreviewSegment[],
  activeCommentId: string | null,
  onSelectComment: (cid: string) => void,
) {
  return segments.map((seg, idx) => {
    const cids = seg.comment_ids ?? [];
    const textNode = seg.bold ? <strong>{seg.text}</strong> : seg.text;
    if (!cids.length) {
      return <span key={idx}>{textNode}</span>;
    }
    const isActive = activeCommentId !== null && cids.includes(activeCommentId);
    const primaryCid = isActive && activeCommentId ? activeCommentId : cids[0];
    return (
      <mark
        key={idx}
        className="cdm-doc-mark"
        data-comment-ids={cids.join(" ")}
        data-active={isActive ? "true" : undefined}
        onClick={(event) => {
          event.stopPropagation();
          onSelectComment(primaryCid);
        }}
        title={cids.length > 1 ? `批注（此处共 ${cids.length} 条，点击查看）` : "批注（点击查看）"}
      >
        {textNode}
      </mark>
    );
  });
}

function formatCommentDate(raw: string): string {
  const s = (raw || "").trim();
  if (!s || s.startsWith("2026-08-30")) return "";
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return "";
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}/${m}/${day}`;
}

export function PlanDocDrawer() {
  const {
    leftDrawerOpen,
    rightDrawerOpen,
    drawerPane,
    planPreviewTarget,
    planPreviewDoc,
    planPreviewLoading,
    planPreviewError,
    planPreviewActiveCommentId,
    planPreviewCollapsed,
    planPreviewFocusRequest,
  } = useApp();

  const collapsed = planPreviewTarget !== null && planPreviewCollapsed;
  const visible = leftDrawerOpen && drawerPane === "plan" && planPreviewTarget !== null && !collapsed;
  const hasComments = Boolean(planPreviewDoc && planPreviewDoc.comments.length > 0);

  const orderedComments = useMemo(() => {
    if (!planPreviewDoc || !planPreviewDoc.comments.length) return [];
    const blockOrder = new Map<string, number>();
    planPreviewDoc.blocks.forEach((b, idx) => blockOrder.set(b.id, idx));
    return [...planPreviewDoc.comments]
      .map((comment, idx) => ({
        comment,
        idx,
        order: comment.block_id ? (blockOrder.get(comment.block_id) ?? 1e9) : 1e9,
      }))
      .sort((a, b) => a.order - b.order || a.idx - b.idx)
      .map((entry) => entry.comment);
  }, [planPreviewDoc]);

  const activeCommentIndex = useMemo(() => {
    if (!orderedComments.length) return -1;
    if (!planPreviewActiveCommentId) return 0;
    const idx = orderedComments.findIndex((c) => c.id === planPreviewActiveCommentId);
    return idx >= 0 ? idx : 0;
  }, [orderedComments, planPreviewActiveCommentId]);

  const [drawerWidth, setDrawerWidth] = useState<number>(780);
  const [resizing, setResizing] = useState(false);
  const [lightboxUrl, setLightboxUrl] = useState<string | null>(null);
  const [tocValue, setTocValue] = useState<string>("");
  const [layout, setLayout] = useState<CommentsLayout>(EMPTY_LAYOUT);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const pageRef = useRef<HTMLDivElement | null>(null);
  const commentsRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);
  const rafRef = useRef<number | null>(null);

  useEffect(() => {
    setTocValue("");
    setLightboxUrl(null);
    setLayout(EMPTY_LAYOUT);
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [planPreviewTarget]);

  useEffect(() => {
    if (!planPreviewDoc) return;
    setDrawerWidth((current) => {
      if (hasComments && current < 700) return 780;
      if (!hasComments && current > 660) return 600;
      return current;
    });
    // Pre-warm all sheets cited by comments so clicking "查看图纸 XX/33" switches instantaneously
    const refs = planPreviewDoc.comments.flatMap((c) => c.sheet_refs);
    if (refs.length) prefetchSheetsByFormalNumbers(refs);
  }, [hasComments, planPreviewDoc]);

  const computeUnifiedLayout = useCallback(() => {
    const canvasEl = canvasRef.current;
    const pageEl = pageRef.current;
    const commentsEl = commentsRef.current;
    const comments = planPreviewDoc?.comments ?? [];
    if (!canvasEl || !pageEl || !commentsEl || !comments.length) {
      setLayout(EMPTY_LAYOUT);
      return;
    }

    const canvasRect = canvasEl.getBoundingClientRect();
    const pageRect = pageEl.getBoundingClientRect();
    const commentsRect = commentsEl.getBoundingClientRect();
    if (canvasRect.width <= 0) return;

    const bendX = pageRect.right - canvasRect.left;
    const commentsOffsetY = commentsRect.top - canvasRect.top;
    const cardGap = 6;

    type MeasuredComment = {
      comment: PlanPreviewComment;
      index: number;
      cardH: number;
      cardX: number;
      desiredTop: number;
      startX: number;
      anchorY: number;
    };

    const measured: MeasuredComment[] = [];
    for (let index = 0; index < comments.length; index++) {
      const comment = comments[index];
      const cardEl = commentsEl.querySelector<HTMLElement>(
        `[data-comment-id="${CSS.escape(comment.id)}"]`,
      );
      if (!cardEl) continue;

      const markEl = pageEl.querySelector<HTMLElement>(
        `mark[data-comment-ids~="${CSS.escape(comment.id)}"]`,
      );
      const blockEl =
        !markEl && comment.block_id
          ? pageEl.querySelector<HTMLElement>(
              `[data-block-id="${CSS.escape(comment.block_id)}"]`,
            )
          : null;
      const anchorEl = markEl ?? blockEl;

      const cardH = Math.max(48, cardEl.offsetHeight);
      const cardX = commentsRect.left - canvasRect.left + cardEl.offsetLeft;
      let desiredTop = 0;
      let startX = bendX;
      let anchorY = commentsOffsetY + 16;

      if (anchorEl) {
        const clientRects = markEl ? anchorEl.getClientRects() : null;
        const lineRect =
          clientRects && clientRects.length > 0
            ? clientRects[clientRects.length - 1]
            : anchorEl.getBoundingClientRect();
        const fullRect = anchorEl.getBoundingClientRect();

        // For tall block fallbacks (e.g. large tables/figures without inline <mark>), anchor near top
        anchorY =
          !markEl && fullRect.height > 64
            ? fullRect.top + 14 - canvasRect.top
            : lineRect.bottom - 1 - canvasRect.top;
        desiredTop = Math.max(0, fullRect.top - commentsRect.top - 4);
        startX = Math.max(
          pageRect.left - canvasRect.left,
          Math.min(bendX, lineRect.right - canvasRect.left),
        );
      }

      measured.push({
        comment,
        index,
        cardH,
        cardX,
        desiredTop,
        startX,
        anchorY,
      });
    }

    // Order margin cards top-to-bottom by document anchor position (preserve original order for ties)
    measured.sort((a, b) => a.desiredTop - b.desiredTop || a.index - b.index);

    const tops: Record<string, number> = {};
    const connectors: ConnectorLine[] = [];
    let cursorY = 0;

    for (const item of measured) {
      const cardTop = Math.max(item.desiredTop, cursorY);
      tops[item.comment.id] = cardTop;
      cursorY = cardTop + item.cardH + cardGap;

      const cardY = commentsOffsetY + cardTop + Math.min(18, item.cardH * 0.35);
      const active = planPreviewActiveCommentId === item.comment.id;
      connectors.push({
        id: item.comment.id,
        active,
        points: `${item.startX.toFixed(1)},${item.anchorY.toFixed(1)} ${bendX.toFixed(1)},${item.anchorY.toFixed(1)} ${item.cardX.toFixed(1)},${cardY.toFixed(1)}`,
      });
    }

    // Inactive dashed lines underneath, active solid line on top
    connectors.sort((a, b) => Number(a.active) - Number(b.active));
    const nextMinHeight = Math.ceil(cursorY + 16);

    setLayout((prev) => {
      if (
        prev.ready &&
        prev.minHeight === nextMinHeight &&
        prev.connectors.length === connectors.length &&
        prev.connectors.every(
          (c, i) =>
            c.id === connectors[i].id &&
            c.active === connectors[i].active &&
            c.points === connectors[i].points,
        ) &&
        Object.keys(prev.tops).length === Object.keys(tops).length &&
        Object.keys(tops).every((k) => Math.abs((prev.tops[k] ?? -1) - tops[k]) < 0.5)
      ) {
        return prev;
      }
      return {
        tops,
        minHeight: nextMinHeight,
        connectors,
        ready: true,
      };
    });
  }, [planPreviewDoc, planPreviewActiveCommentId]);

  const scheduleLayout = useCallback(() => {
    if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      computeUnifiedLayout();
    });
  }, [computeUnifiedLayout]);

  useEffect(() => {
    if (!visible || !hasComments) {
      setLayout(EMPTY_LAYOUT);
      return;
    }
    scheduleLayout();
    const t1 = window.setTimeout(scheduleLayout, 120);
    const t2 = window.setTimeout(scheduleLayout, 360);
    window.addEventListener("resize", scheduleLayout);

    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(scheduleLayout) : null;
    if (ro && canvasRef.current) ro.observe(canvasRef.current);
    if (ro && pageRef.current) ro.observe(pageRef.current);

    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      window.removeEventListener("resize", scheduleLayout);
      ro?.disconnect();
    };
  }, [visible, hasComments, drawerWidth, rightDrawerOpen, planPreviewDoc, planPreviewActiveCommentId, scheduleLayout]);

  useEffect(() => {
    if (!resizing) return;
    const onMove = (event: globalThis.PointerEvent) => {
      const active = dragRef.current;
      if (!active || event.pointerId !== active.pointerId) return;
      const next = Math.max(420, Math.min(1160, active.startWidth + (event.clientX - active.startX)));
      setDrawerWidth(next);
    };
    const onUp = (event: globalThis.PointerEvent) => {
      const active = dragRef.current;
      if (!active || event.pointerId !== active.pointerId) return;
      dragRef.current = null;
      setResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      dragRef.current = null;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, [resizing]);

  const onResizePointerDown = useCallback(
    (event: PointerEvent<HTMLDivElement>) => {
      if (event.button !== 0) return;
      event.preventDefault();
      dragRef.current = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startWidth: drawerWidth,
      };
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      setResizing(true);
    },
    [drawerWidth],
  );

  const scrollToBlock = useCallback((blockId: string | null) => {
    if (!blockId || !pageRef.current) return;
    const node = pageRef.current.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(blockId)}"]`);
    if (node) node.scrollIntoView({ behavior: "smooth", block: "center" });
  }, []);

  const scrollToComment = useCallback(
    (comment: PlanPreviewComment | null, behavior: ScrollBehavior = "smooth") => {
      if (!comment || !pageRef.current) return;
      const anchor =
        pageRef.current.querySelector<HTMLElement>(
          `mark[data-comment-ids~="${CSS.escape(comment.id)}"]`,
        ) ??
        (comment.block_id
          ? pageRef.current.querySelector<HTMLElement>(
              `[data-block-id="${CSS.escape(comment.block_id)}"]`,
            )
          : null);
      if (anchor) {
        anchor.scrollIntoView({ behavior, block: "center" });
        return;
      }
      if (commentsRef.current) {
        const card = commentsRef.current.querySelector<HTMLElement>(
          `[data-comment-id="${CSS.escape(comment.id)}"]`,
        );
        card?.scrollIntoView({ behavior, block: "center" });
      }
    },
    [],
  );

  // Consume one-shot focus requests (from chat jump, 2D red-box locate, or restore pill)
  useEffect(() => {
    if (!visible || !planPreviewDoc || !planPreviewFocusRequest) return;
    const targetComment = planPreviewFocusRequest.commentId
      ? planPreviewDoc.comments.find((c) => c.id === planPreviewFocusRequest.commentId) ?? null
      : null;
    const timer = window.setTimeout(() => {
      if (targetComment) {
        scrollToComment(targetComment, "smooth");
      } else if (planPreviewFocusRequest.blockId) {
        scrollToBlock(planPreviewFocusRequest.blockId);
      }
      scheduleLayout();
    }, 60);
    return () => window.clearTimeout(timer);
  }, [visible, planPreviewDoc, planPreviewFocusRequest, scrollToComment, scrollToBlock, scheduleLayout]);

  // Close embedded image lightbox on Esc before Shell closes the doc drawer
  useEffect(() => {
    if (!lightboxUrl) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setLightboxUrl(null);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [lightboxUrl]);

  const handleSelectCommentFromDoc = useCallback((commentId: string) => {
    setPlanPreviewActiveComment(commentId);
  }, []);

  const handleSelectCommentFromRail = useCallback(
    (comment: PlanPreviewComment) => {
      setPlanPreviewActiveComment(comment.id);
      // Only scroll if the anchor is out of the current viewport so clicking nearby cards feels steady like Word
      if (pageRef.current && scrollRef.current) {
        const anchor =
          pageRef.current.querySelector<HTMLElement>(
            `mark[data-comment-ids~="${CSS.escape(comment.id)}"]`,
          ) ??
          (comment.block_id
            ? pageRef.current.querySelector<HTMLElement>(
                `[data-block-id="${CSS.escape(comment.block_id)}"]`,
              )
            : null);
        if (anchor) {
          const vp = scrollRef.current.getBoundingClientRect();
          const ar = anchor.getBoundingClientRect();
          if (ar.bottom < vp.top + 20 || ar.top > vp.bottom - 20) {
            anchor.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        }
      }
    },
    [],
  );

  const stepComment = useCallback(
    (delta: number) => {
      if (!orderedComments.length) return;
      const current = activeCommentIndex >= 0 ? activeCommentIndex : 0;
      const nextIndex = (current + delta + orderedComments.length) % orderedComments.length;
      const target = orderedComments[nextIndex];
      if (!target) return;
      setPlanPreviewActiveComment(target.id);
      scrollToComment(target, "smooth");
    },
    [orderedComments, activeCommentIndex, scrollToComment],
  );

  const jumpCurrentComment = useCallback(() => {
    if (!orderedComments.length) return;
    const target = orderedComments[activeCommentIndex >= 0 ? activeCommentIndex : 0] ?? orderedComments[0];
    if (!target) return;
    setPlanPreviewActiveComment(target.id);
    scrollToComment(target, "smooth");
  }, [orderedComments, activeCommentIndex, scrollToComment]);

  const downloadHref = useMemo(
    () => (planPreviewDoc?.download_url ? bridgeAbsoluteUrl(planPreviewDoc.download_url) : null),
    [planPreviewDoc],
  );

  if (collapsed && planPreviewTarget) {
    const countSuffix =
      orderedComments.length > 0
        ? ` · 第 ${Math.max(1, activeCommentIndex + 1)}/${orderedComments.length} 条批注`
        : "";
    return (
      <div
        className="cdm-doc-restore-pill cdm-glass"
        data-left-open={leftDrawerOpen ? "true" : "false"}
        role="region"
        aria-label="已收起的方案预览"
      >
        <button
          type="button"
          className="cdm-doc-restore-btn"
          onClick={restorePlanPreview}
          title={`展开返回：${planPreviewDoc?.filename || planPreviewTarget.label}`}
        >
          <WordAppIcon />
          <span>
            返回批注文档
            <small>{countSuffix}</small>
          </span>
        </button>
        <button
          type="button"
          className="cdm-doc-restore-close"
          aria-label="关闭文档预览"
          title="关闭预览"
          onClick={closePlanPreview}
        >
          ×
        </button>
      </div>
    );
  }

  if (!visible) return null;

  const renderBlock = (block: PlanPreviewBlock) => {
    const touchedActive =
      planPreviewActiveCommentId !== null && block.comment_ids.includes(planPreviewActiveCommentId);

    if (block.kind === "heading") {
      const Tag = block.level <= 1 ? "h2" : block.level === 2 ? "h3" : "h4";
      return (
        <Tag
          key={block.id}
          data-block-id={block.id}
          className="cdm-doc-heading"
          data-level={block.level}
          data-comment-active={touchedActive ? "true" : undefined}
        >
          {renderSegments(block.segments, planPreviewActiveCommentId, handleSelectCommentFromDoc)}
        </Tag>
      );
    }

    if (block.kind === "paragraph") {
      return (
        <p
          key={block.id}
          data-block-id={block.id}
          className="cdm-doc-paragraph"
          data-has-comment={block.comment_ids.length ? "true" : undefined}
          data-comment-active={touchedActive ? "true" : undefined}
        >
          {renderSegments(block.segments, planPreviewActiveCommentId, handleSelectCommentFromDoc)}
        </p>
      );
    }

    if (block.kind === "image") {
      const src = bridgeAbsoluteUrl(block.url);
      return (
        <figure
          key={block.id}
          data-block-id={block.id}
          className="cdm-doc-figure"
          data-comment-active={touchedActive ? "true" : undefined}
        >
          <img
            src={src}
            alt={block.media_name}
            loading="lazy"
            onLoad={scheduleLayout}
            onClick={() => setLightboxUrl(src)}
            title="点击放大查看原图"
          />
        </figure>
      );
    }

    return (
      <div
        key={block.id}
        data-block-id={block.id}
        className="cdm-doc-table-wrap"
        data-comment-active={touchedActive ? "true" : undefined}
      >
        <table className="cdm-doc-table">
          <tbody>
            {block.rows.map((row, rIdx) => (
              <tr key={rIdx}>
                {row.map((cell, cIdx) => {
                  const cellActive =
                    planPreviewActiveCommentId !== null &&
                    cell.comment_ids.includes(planPreviewActiveCommentId);
                  return (
                    <td
                      key={cIdx}
                      colSpan={cell.col_span > 1 ? cell.col_span : undefined}
                      rowSpan={cell.row_span > 1 ? cell.row_span : undefined}
                      data-comment-active={cellActive ? "true" : undefined}
                    >
                      {cell.paragraphs.map((para, pIdx) => (
                        <div key={pIdx} className="cdm-doc-cell-p">
                          {renderSegments(
                            para.segments,
                            planPreviewActiveCommentId,
                            handleSelectCommentFromDoc,
                          )}
                        </div>
                      ))}
                      {cell.images.map((img, iIdx) => {
                        const src = bridgeAbsoluteUrl(img.url);
                        return (
                          <img
                            key={iIdx}
                            src={src}
                            alt={img.media_name}
                            className="cdm-doc-cell-img"
                            loading="lazy"
                            onLoad={scheduleLayout}
                            onClick={() => setLightboxUrl(src)}
                          />
                        );
                      })}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  };

  return (
    <>
      <aside
        className="cdm-doc-drawer"
        aria-label="施工方案预览"
        data-right-open={rightDrawerOpen ? "true" : "false"}
        data-has-comments={hasComments ? "true" : "false"}
        style={{ width: drawerWidth }}
      >
        <header className="cdm-doc-head">
          <div className="cdm-doc-head-title">
            <WordAppIcon />
            <strong title={planPreviewDoc?.filename || planPreviewTarget.label}>
              {planPreviewDoc?.filename || planPreviewTarget.label}
            </strong>
          </div>
          <div className="cdm-doc-head-actions">
            {planPreviewDoc && planPreviewDoc.toc.length > 0 ? (
              <select
                className="cdm-doc-toc-select"
                aria-label="章节跳转"
                value={tocValue}
                onChange={(event) => {
                  const bid = event.target.value;
                  setTocValue(bid);
                  scrollToBlock(bid);
                }}
              >
                <option value="">目录导航…</option>
                {planPreviewDoc.toc.map((item) => (
                  <option key={item.block_id} value={item.block_id}>
                    {item.level > 1 ? `${"　".repeat(Math.min(2, item.level - 1))}${item.text}` : item.text}
                  </option>
                ))}
              </select>
            ) : null}
            {hasComments && orderedComments.length > 0 ? (
              <div className="cdm-word-stepper" role="group" aria-label="批注步进导航">
                <button
                  type="button"
                  className="cdm-word-stepper-btn"
                  onClick={() => stepComment(-1)}
                  title="上一条批注"
                  aria-label="上一条批注"
                >
                  ‹
                </button>
                <button
                  type="button"
                  className="cdm-word-stepper-count"
                  onClick={jumpCurrentComment}
                  title="定位到当前批注"
                >
                  {Math.max(1, activeCommentIndex + 1)}/{orderedComments.length}
                </button>
                <button
                  type="button"
                  className="cdm-word-stepper-btn"
                  onClick={() => stepComment(1)}
                  title="下一条批注"
                  aria-label="下一条批注"
                >
                  ›
                </button>
              </div>
            ) : null}
            <button
              type="button"
              className="cdm-word-tool-btn"
              onClick={() => setPlanPreviewCollapsed(true)}
              title="暂时收起文档预览以便查看 2D 图纸"
            >
              收起看图
            </button>
            {downloadHref ? (
              <a
                className="cdm-word-tool-btn cdm-doc-download-link"
                href={downloadHref}
                download={planPreviewDoc?.filename || undefined}
                title="下载 DOCX 原文件"
              >
                下载
              </a>
            ) : null}
            <button
              type="button"
              className="cdm-doc-close-btn"
              aria-label="关闭文档预览"
              title="关闭（Esc）"
              onClick={closePlanPreview}
            >
              ×
            </button>
          </div>
        </header>

        <div ref={scrollRef} className="cdm-doc-scroll">
          <div
            ref={canvasRef}
            className="cdm-doc-canvas"
            data-split={hasComments ? "two-col" : "single"}
          >
            <div ref={pageRef} className="cdm-doc-page">
              {planPreviewLoading ? <div className="cdm-word-status">正在打开文档…</div> : null}
              {!planPreviewLoading && planPreviewError ? (
                <div className="cdm-word-error">{planPreviewError}</div>
              ) : null}
              {!planPreviewLoading && !planPreviewError && planPreviewDoc
                ? planPreviewDoc.blocks.map(renderBlock)
                : null}
            </div>

            {hasComments && planPreviewDoc ? (
              <section
                ref={commentsRef}
                className="cdm-doc-comments"
                aria-label="批注"
                style={{
                  minHeight: layout.minHeight || undefined,
                  visibility: layout.ready ? "visible" : "hidden",
                }}
              >
                {planPreviewDoc.comments.map((comment) => {
                  const active = planPreviewActiveCommentId === comment.id;
                  const author = comment.author || "CADH";
                  const dateText = formatCommentDate(comment.date);
                  const top = layout.tops[comment.id] ?? 0;
                  return (
                    <article
                      key={comment.id}
                      data-comment-id={comment.id}
                      className="cdm-doc-comment-card"
                      data-active={active ? "true" : undefined}
                      style={{ top }}
                      onClick={() => handleSelectCommentFromRail(comment)}
                    >
                      <div className="cdm-doc-comment-meta">
                        <span className="cdm-doc-comment-author">{author}</span>
                        {dateText ? <span className="cdm-doc-comment-date">{dateText}</span> : null}
                      </div>
                      <p className="cdm-doc-comment-text">{comment.text}</p>
                      {comment.sheet_refs.length > 0 ? (
                        <div className="cdm-doc-comment-sheets">
                          {comment.sheet_refs.map((ref) => (
                            <button
                              key={ref}
                              type="button"
                              className="cdm-word-sheet-link"
                              onClick={(event) => {
                                event.stopPropagation();
                                void openSheetByFormalNumber(ref, {
                                  commentId: comment.id,
                                  commentText: comment.text,
                                });
                              }}
                              title={`收起文档并在 2D 画布定位图纸 ${ref} 及对应红框`}
                            >
                              查看图纸 {ref}
                            </button>
                          ))}
                        </div>
                      ) : null}
                    </article>
                  );
                })}
              </section>
            ) : null}

            {hasComments && layout.ready && layout.connectors.length > 0 ? (
              <svg className="cdm-doc-connectors" aria-hidden="true">
                {layout.connectors.map((line) => (
                  <polyline
                    key={line.id}
                    points={line.points}
                    className="cdm-doc-connector-line"
                    data-active={line.active ? "true" : undefined}
                  />
                ))}
              </svg>
            ) : null}
          </div>
        </div>

        <div
          role="separator"
          aria-orientation="vertical"
          className="cdm-doc-resize-handle"
          data-dragging={resizing ? "true" : undefined}
          title="左右拖动调整文档预览宽度"
          onPointerDown={onResizePointerDown}
        />
      </aside>

      {lightboxUrl ? (
        <div
          className="cdm-doc-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="放大查看嵌入图片"
          onClick={() => setLightboxUrl(null)}
        >
          <img src={lightboxUrl} alt="方案原图放大" onClick={(e) => e.stopPropagation()} />
          <button
            type="button"
            className="cdm-doc-lightbox-close"
            aria-label="关闭大图"
            onClick={() => setLightboxUrl(null)}
          >
            ×
          </button>
        </div>
      ) : null}
    </>
  );
}
