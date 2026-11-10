import { useEffect, useRef, useState } from "react";
import { listSheets, type InboxEntry, type SheetSummary } from "../api/bridge";
import {
  activateSheet,
  dismissPlanUpload,
  loadInbox,
  openUploadedPlan,
  setDrawerPane,
  uploadPlan,
  useApp,
} from "../state/store";
import { FindingListPanel } from "./FindingListPanel";
import { PlanPanel } from "./PlanPanel";

function FolderIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M2.5 4.2h4.1l1.2 1.4H13.5v6.2H2.5z" />
    </svg>
  );
}

function DwgIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <rect x="2.5" y="3" width="11" height="10" rx="1.4" />
      <path d="M5 6.2h6M5 8.4h6M5 10.6h3.5" />
    </svg>
  );
}

function ReferenceIcon({ suffix }: { suffix: string }) {
  const folded = suffix.toLowerCase();
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M4 2.8h5.2L12.2 6v7.2H4z" />
      <path d="M9.2 2.8V6H12" />
      {folded === ".txt" || folded === ".md" ? <path d="M6 8.2h4.2M6 10.2h3" /> : <path d="M6 9.2h4.2" />}
    </svg>
  );
}

function Twist({ open }: { open: boolean }) {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true" className={open ? "cdm-twist-open" : undefined}>
      <path d="M6 4.5 11 8 6 11.5z" />
    </svg>
  );
}

function fileSuffix(name: string): string {
  const index = name.lastIndexOf(".");
  return index >= 0 ? name.slice(index) : "";
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) {
    const kb = bytes / 1024;
    return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function InboxRow({ entry }: { entry: InboxEntry }) {
  const suffix = fileSuffix(entry.stored_name);
  const label = entry.title || entry.stored_name;
  return (
    <div className="cdm-tree-row" data-inbox-category={entry.category} data-inbox-suffix={suffix}>
      {entry.category === "dwg" ? <DwgIcon /> : <ReferenceIcon suffix={suffix} />}
      <span>
        {label}
        <small>
          {suffix ? `${suffix} · ` : ""}
          {entry.stored_name}
          {" · "}
          {formatBytes(entry.bytes)}
        </small>
      </span>
    </div>
  );
}

export function FileTreePanel() {
  const { drawerPane } = useApp();
  return (
    <div
      className="cdm-file-tree"
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        minHeight: 0,
        overflow: "hidden",
      }}
    >
      <header className="cdm-panel-head cdm-file-tree-head" style={{ flex: "0 0 auto" }}>
        <div className="cdm-drawer-tabs" role="tablist" aria-label="左抽屉页签">
          <button
            type="button"
            role="tab"
            className="cdm-drawer-tab"
            data-pane="files"
            data-active={drawerPane === "files"}
            aria-selected={drawerPane === "files"}
            onClick={() => setDrawerPane("files")}
          >
            文件
          </button>
          <button
            type="button"
            role="tab"
            className="cdm-drawer-tab"
            data-pane="plan"
            data-active={drawerPane === "plan"}
            aria-selected={drawerPane === "plan"}
            onClick={() => setDrawerPane("plan")}
          >
            方案
          </button>
          <button
            type="button"
            role="tab"
            className="cdm-drawer-tab"
            data-pane="findings"
            data-active={drawerPane === "findings"}
            aria-selected={drawerPane === "findings"}
            onClick={() => setDrawerPane("findings")}
          >
            问题
          </button>
        </div>
      </header>
      {drawerPane === "plan" ? (
        <PlanPanel />
      ) : drawerPane === "findings" ? (
        <FindingListPanel />
      ) : (
        <FileInboxAndSheets />
      )}
    </div>
  );
}

function PlanUploadButton() {
  const { projectId, planUpload } = useApp();
  const inputRef = useRef<HTMLInputElement>(null);
  const label =
    planUpload.status === "uploading" ? "上传中…" : planUpload.status === "processing" ? "入库中…" : "上传施工方案";
  return (
    <>
      <button
        type="button"
        className="cdm-plan-check-btn"
        disabled={!projectId || planUpload.status === "uploading" || planUpload.status === "processing"}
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

function PlanUploadStatus() {
  const { planUpload } = useApp();
  const { status, name, entryId, message } = planUpload;
  if (status === "idle") return null;
  const file = name ?? "文件";
  const text =
    status === "uploading"
      ? `正在上传 ${file}`
      : status === "processing"
        ? `${file} 已上传，正在入库…`
        : status === "ingested"
          ? `${file} 已入库${message ? ` · ${message}` : ""}`
          : status === "failed"
            ? `${file} ${entryId ? "入库失败" : "上传失败"}${message ? `：${message}` : ""}`
            : `${file} 仍在入库，稍后在「方案」页查看`;
  const settled = status !== "uploading" && status !== "processing";
  return (
    <div className="cdm-upload-status" data-status={status} role="status">
      <span>{text}</span>
      {status === "ingested" || status === "timeout" ? (
        <button type="button" className="cdm-plan-ref" onClick={() => void openUploadedPlan()}>
          查看
        </button>
      ) : null}
      {settled ? (
        <button type="button" className="cdm-upload-dismiss" aria-label="关闭" onClick={dismissPlanUpload}>
          ×
        </button>
      ) : null}
    </div>
  );
}

function FileInboxAndSheets() {
  const { projects, projectId, drawingId, sheets, inbox, inboxLoading, inboxError } = useApp();
  const [expandedProjects, setExpandedProjects] = useState<Set<string>>(() => new Set([projectId]));
  const [sheetCache, setSheetCache] = useState<Record<string, SheetSummary[]>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSheetCache((current) => ({ ...current, [projectId]: sheets }));
  }, [projectId, sheets]);

  useEffect(() => {
    if (!projectId) return;
    setExpandedProjects((current) => {
      if (current.has(projectId)) return current;
      const next = new Set(current);
      next.add(projectId);
      return next;
    });
  }, [projectId]);

  useEffect(() => {
    void loadInbox(projectId);
  }, [projectId]);

  const sheetsOf = (id: string): SheetSummary[] | undefined =>
    sheetCache[id] ?? (id === projectId ? sheets : undefined);

  const toggleProject = async (id: string): Promise<void> => {
    const next = new Set(expandedProjects);
    if (next.has(id)) {
      next.delete(id);
      setExpandedProjects(next);
      return;
    }
    next.add(id);
    setExpandedProjects(next);
    if (sheetsOf(id)) return;
    try {
      setError(null);
      const result = await listSheets(id);
      setSheetCache((current) => ({ ...current, [id]: result.sheets }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法加载图号");
    }
  };

  const openSheet = async (pid: string, sheet: SheetSummary): Promise<void> => {
    try {
      setError(null);
      await activateSheet(pid, sheet.drawing_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法打开图号");
    }
  };

  return (
    <>
      <section
        aria-label="文件"
        style={{
          flex: "4 1 0",
          minHeight: 72,
          overflow: "auto",
        }}
      >
        <header className="cdm-panel-head">
          <span>文件</span>
          <PlanUploadButton />
        </header>
        <PlanUploadStatus />
        {inboxError ? <div className="cdm-error">{inboxError}</div> : null}
        {inboxLoading && inbox.length === 0 && !inboxError ? (
          <div className="cdm-history-empty">正在加载…</div>
        ) : null}
        {!inboxLoading && !inboxError && inbox.length === 0 ? (
          <div className="cdm-history-empty">暂无上传文件</div>
        ) : null}
        {inbox.map((entry, index) => (
          // entry_id is a content hash, so re-uploading the same bytes under a
          // new name repeats it. The index is what keeps the key unique.
          <InboxRow key={`${entry.entry_id || entry.stored_name}:${index}`} entry={entry} />
        ))}
      </section>
      <div
        role="separator"
        style={{
          flex: "0 0 auto",
          height: 1,
          margin: "4px 0 8px",
          background: "var(--cdm-border)",
        }}
      />
      <section
        aria-label="图纸"
        style={{
          flex: "6 1 0",
          minHeight: 96,
          overflow: "auto",
        }}
      >
        <header className="cdm-panel-head">图纸</header>
        {error ? <div className="cdm-error">{error}</div> : null}
        {projects.map((project) => {
          const open = expandedProjects.has(project.project_id);
          const projectSheets = sheetsOf(project.project_id);
          return (
            <div key={project.project_id} className="cdm-tree-block">
              <button
                type="button"
                className="cdm-tree-row"
                data-active={project.project_id === projectId}
                onClick={() => void toggleProject(project.project_id)}
              >
                <Twist open={open} />
                <FolderIcon />
                <span>
                  {project.project_id}
                  <small>{project.title}</small>
                </span>
              </button>
              {open ? (
                <div className="cdm-tree-children">
                  {(projectSheets ?? []).map((sheet) => {
                    const sheetActive =
                      project.project_id === projectId && sheet.drawing_id === drawingId;
                    return (
                      <button
                        key={sheet.drawing_id}
                        type="button"
                        className="cdm-tree-row"
                        data-active={sheetActive}
                        onClick={() => void openSheet(project.project_id, sheet)}
                      >
                        <span>
                          {sheet.drawing_id}
                          <small>{sheet.title}</small>
                        </span>
                      </button>
                    );
                  })}
                </div>
              ) : null}
            </div>
          );
        })}
      </section>
    </>
  );
}
