import { useEffect, useRef, useState } from "react";
import { useVerticalSplit } from "./useVerticalSplit";
import {
  deletePlanAnnotationItem,
  dismissPlanUpload,
  loadPlanAnnotations,
  loadPlanDocs,
  openPlanPreview,
  uploadPlan,
  useApp,
} from "../state/store";

const EMPTY_UPLOAD_GUIDE = "暂无已上传的施工方案。点击右上角「上传方案」导入 DOCX。";
const EMPTY_ANNOTATION_GUIDE = "暂无批注版施工方案。在右侧发起审查并生成 Word 批注版后会自动出现在这里。";

function DocIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M4 2.4h5.2L12.4 5.6v8H4z" />
      <path d="M9.2 2.4v3.2h3.2" />
      <path d="M6 8.2h4.4M6 10.6h3.2" />
    </svg>
  );
}

function CommentDocIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3.2 2.4h5.2L11.6 5.6v2.2" />
      <path d="M3.2 2.4v10.8h4.2" />
      <path d="M8.6 8.8h4.8v3.6h-2.1L9.8 14v-1.6H8.6z" />
    </svg>
  );
}

function documentLabel(doc: {
  original_name?: string | null;
  title?: string | null;
  stored_name?: string | null;
  inbox_entry_id: string;
}): string {
  return doc.original_name || doc.title || doc.stored_name || doc.inbox_entry_id;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) {
    const kb = bytes / 1024;
    return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatShortTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const mm = String(date.getMonth() + 1).padStart(2, "0");
  const dd = String(date.getDate()).padStart(2, "0");
  const hh = String(date.getHours()).padStart(2, "0");
  const min = String(date.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${min}`;
}

function PlanUploadInlineButton() {
  const { projectId, planUpload } = useApp();
  const inputRef = useRef<HTMLInputElement>(null);
  const busy = planUpload.status === "uploading" || planUpload.status === "processing";
  const label =
    planUpload.status === "uploading" ? "上传中…" : planUpload.status === "processing" ? "入库中…" : "上传方案";
  return (
    <>
      <button
        type="button"
        className="cdm-plan-check-btn"
        disabled={!projectId || busy}
        onClick={() => inputRef.current?.click()}
      >
        {label}
      </button>
      <input
        ref={inputRef}
        type="file"
        accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        hidden
        onChange={(event) => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = "";
          if (file) void uploadPlan(file);
        }}
      />
    </>
  );
}

export function PlanPanel() {
  const {
    projectId,
    planDocs,
    planLoading,
    planError,
    planAnnotations,
    planAnnotationsLoading,
    planAnnotationsError,
    planPreviewTarget,
    planUpload,
  } = useApp();

  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(null);
  const [deletingName, setDeletingName] = useState<string | null>(null);

  useEffect(() => {
    void loadPlanDocs(projectId);
    void loadPlanAnnotations(projectId);
  }, [projectId]);

  useEffect(() => {
    if (!confirmDeleteName) return;
    const timer = window.setTimeout(() => setConfirmDeleteName(null), 3200);
    return () => window.clearTimeout(timer);
  }, [confirmDeleteName]);

  const { containerRef, topStyle, bottomStyle, separatorProps, separatorLineStyle } = useVerticalSplit({
    initialRatio: 0.48,
    minTop: 84,
    minBottom: 96,
    storageKey: "cdm.leftDrawer.planSplit",
  });

  return (
    <div ref={containerRef} className="cdm-plan-panel" aria-label="方案">
      <section className="cdm-plan-upper" aria-label="施工方案" style={topStyle}>
        <header className="cdm-panel-head">
          <span>施工方案</span>
          <PlanUploadInlineButton />
        </header>
        {planUpload.status !== "idle" ? (
          <div className="cdm-upload-status" data-status={planUpload.status} role="status">
            <span>
              {planUpload.status === "uploading"
                ? `正在上传 ${planUpload.name ?? "文件"}`
                : planUpload.status === "processing"
                  ? `${planUpload.name ?? "文件"} 已上传，正在入库…`
                  : planUpload.status === "ingested"
                    ? `${planUpload.name ?? "文件"} 已入库`
                    : `${planUpload.name ?? "文件"} 处理异常${planUpload.message ? `：${planUpload.message}` : ""}`}
            </span>
            {planUpload.status !== "uploading" && planUpload.status !== "processing" ? (
              <button
                type="button"
                className="cdm-upload-dismiss"
                aria-label="关闭"
                onClick={dismissPlanUpload}
              >
                ×
              </button>
            ) : null}
          </div>
        ) : null}
        {planError ? <div className="cdm-error">{planError}</div> : null}
        {planLoading && !planDocs.length && !planError ? (
          <div className="cdm-history-empty">正在加载方案…</div>
        ) : null}
        {!planLoading && !planError && !planDocs.length ? (
          <div className="cdm-history-empty">{EMPTY_UPLOAD_GUIDE}</div>
        ) : null}
        {planDocs.map((doc) => {
          const label = documentLabel(doc);
          const active =
            planPreviewTarget?.source === "inbox" && planPreviewTarget.id === doc.inbox_entry_id;
          return (
            <button
              key={doc.inbox_entry_id}
              type="button"
              className="cdm-tree-row cdm-plan-doc-row"
              data-active={active}
              title={`点击在右侧预览：${label}`}
              onClick={() =>
                void openPlanPreview({
                  source: "inbox",
                  id: doc.inbox_entry_id,
                  label,
                })
              }
            >
              <DocIcon />
              <span>
                {label}
                <small>
                  原版方案
                  {doc.section_count != null ? ` · ${doc.section_count} 节` : ""}
                </small>
              </span>
            </button>
          );
        })}
      </section>

      <div {...separatorProps}>
        <div style={separatorLineStyle} />
      </div>

      <section className="cdm-plan-check" aria-label="批注版方案" style={bottomStyle}>
        <header className="cdm-panel-head">
          <span>{planAnnotations.length ? `批注版方案 · ${planAnnotations.length}` : "批注版方案"}</span>
          <button
            type="button"
            className="cdm-plan-check-btn"
            disabled={!projectId || planAnnotationsLoading}
            onClick={() => void loadPlanAnnotations(projectId)}
          >
            {planAnnotationsLoading ? "刷新中…" : "刷新"}
          </button>
        </header>
        {planAnnotationsError ? <div className="cdm-error">{planAnnotationsError}</div> : null}
        {planAnnotationsLoading && !planAnnotations.length && !planAnnotationsError ? (
          <div className="cdm-history-empty">正在加载批注版…</div>
        ) : null}
        {!planAnnotationsLoading && !planAnnotationsError && !planAnnotations.length ? (
          <div className="cdm-history-empty">{EMPTY_ANNOTATION_GUIDE}</div>
        ) : null}
        {planAnnotations.map((item) => {
          const active =
            planPreviewTarget?.source === "annotation" &&
            planPreviewTarget.name === item.stored_name;
          const timeText = formatShortTime(item.modified_at);
          const confirming = confirmDeleteName === item.stored_name;
          const deleting = deletingName === item.stored_name;
          return (
            <div
              key={item.stored_name}
              className="cdm-plan-ann-item"
              data-active={active}
              data-confirming={confirming ? "true" : undefined}
            >
              <button
                type="button"
                className="cdm-tree-row cdm-plan-doc-row"
                data-active={active}
                title={`点击在右侧预览批注版：${item.stored_name}`}
                onClick={() =>
                  void openPlanPreview({
                    source: "annotation",
                    name: item.stored_name,
                    label: item.title,
                  })
                }
              >
                <CommentDocIcon />
                <span>
                  {item.title}
                  <small>
                    {item.comment_count} 条批注
                    {timeText ? ` · ${timeText}` : ""}
                    {" · "}
                    {formatBytes(item.size_bytes)}
                  </small>
                </span>
              </button>
              <button
                type="button"
                className="cdm-plan-ann-delete"
                data-confirming={confirming ? "true" : undefined}
                disabled={deleting}
                aria-label={confirming ? `确认删除 ${item.title}` : `删除 ${item.title}`}
                title={confirming ? "再次点击确认删除此批注版" : "删除此批注版"}
                onClick={async (event) => {
                  event.stopPropagation();
                  if (!confirming) {
                    setConfirmDeleteName(item.stored_name);
                    return;
                  }
                  setDeletingName(item.stored_name);
                  setConfirmDeleteName(null);
                  try {
                    await deletePlanAnnotationItem(item.stored_name);
                  } finally {
                    setDeletingName((curr) => (curr === item.stored_name ? null : curr));
                  }
                }}
              >
                {deleting ? "…" : confirming ? "确认" : "×"}
              </button>
            </div>
          );
        })}
      </section>
    </div>
  );
}
