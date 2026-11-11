import { useEffect, useRef } from "react";
import { PlanCheckPane } from "./PlanCheckPane";
import { PlanSectionTree } from "./PlanSectionTree";
import { loadPlanDocs, selectPlanDocument, useApp } from "../state/store";

const EMPTY_GUIDE =
  "还没有方案文档。请经 inbox 上传 docx / txt / pdf（文件名或标题含「方案」「施工组织」或「专项」），等待 plan_intake 完成后即可在此查看目录。";

/** What a plan.search hit that is not an extracted parameter quotes. */
const MENTION_LABELS: Readonly<Record<string, string>> = {
  body: "正文原文",
  image_transcript: "图片转写·待核对",
  figure_text: "图形内文本框文字",
};

function documentLabel(doc: {
  original_name?: string | null;
  title?: string | null;
  stored_name?: string | null;
  inbox_entry_id: string;
}): string {
  return doc.original_name || doc.title || doc.stored_name || doc.inbox_entry_id;
}

export function PlanPanel() {
  const {
    projectId,
    planDocs,
    planSections,
    planMentions,
    planActiveEntryId,
    planActiveSectionPath,
    planFocusQuote,
    planLoading,
    planError,
  } = useApp();
  const quoteRef = useRef<HTMLQuoteElement | null>(null);

  useEffect(() => {
    void loadPlanDocs(projectId);
  }, [projectId]);

  useEffect(() => {
    if (!planFocusQuote || !quoteRef.current) return;
    quoteRef.current.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [planFocusQuote, planActiveSectionPath]);

  const activeDoc = planDocs.find((item) => item.inbox_entry_id === planActiveEntryId);

  return (
    <div className="cdm-plan-panel" aria-label="方案">
      <section
        className="cdm-plan-upper"
        aria-label="方案文档"
        style={{
          flex: "4 1 0",
          minHeight: 72,
          overflow: "auto",
        }}
      >
        <section className="cdm-plan-block" aria-label="方案文档">
          <header className="cdm-panel-head">方案文档</header>
          {planError ? <div className="cdm-error">{planError}</div> : null}
          {planLoading && !planDocs.length && !planError ? (
            <div className="cdm-history-empty">正在加载方案…</div>
          ) : null}
          {!planLoading && !planError && !planDocs.length ? (
            <div className="cdm-history-empty">{EMPTY_GUIDE}</div>
          ) : null}
          {planDocs.map((doc) => (
            <button
              key={doc.inbox_entry_id}
              type="button"
              className="cdm-tree-row"
              data-active={doc.inbox_entry_id === planActiveEntryId}
              onClick={() => void selectPlanDocument(doc.inbox_entry_id)}
            >
              <span>
                {documentLabel(doc)}
                <small>
                  {doc.original_name && doc.stored_name && doc.original_name !== doc.stored_name
                    ? `${doc.stored_name} · `
                    : ""}
                  {doc.parse_status || "unknown"}
                  {doc.section_count != null ? ` · ${doc.section_count} 节` : ""}
                  {doc.param_count != null ? ` · ${doc.param_count} 参数` : ""}
                </small>
              </span>
            </button>
          ))}
        </section>
        {activeDoc ? (
          <>
            <section className="cdm-plan-block" aria-label="章节">
              <header className="cdm-panel-head">章节</header>
              <PlanSectionTree sections={planSections} />
            </section>
            {planFocusQuote ? (
              <blockquote ref={quoteRef} className="cdm-plan-quote" data-active="true">
                {planActiveSectionPath ? `${planActiveSectionPath} · ` : ""}
                {planFocusQuote}
              </blockquote>
            ) : null}
            {planMentions.length ? (
              <section className="cdm-plan-block" aria-label="点图反查">
                <header className="cdm-panel-head">点图命中</header>
                {planMentions.map((hit, index) => (
                  <div
                    key={hit.match === "body"
                      ? `${hit.inbox_entry_id}#${hit.paragraph_id}`
                      : hit.match && hit.match !== "param"
                        ? `${hit.match}#${index}`
                        : `${hit.fact_ref}-${hit.param_type}`}
                    className="cdm-plan-mention"
                  >
                    <strong>
                      {MENTION_LABELS[hit.match ?? ""] ?? <>{hit.member_id_norm} · {hit.param_type}</>}
                    </strong>
                    <small>
                      {hit.section || hit.section_path}
                      {hit.images_after ? " · 后接未转写图片" : ""}
                      {hit.uncertain ? " · ※ 看不清，需人工核对" : ""}
                    </small>
                    {hit.quote ? <blockquote className="cdm-plan-quote">{hit.quote}</blockquote> : null}
                  </div>
                ))}
              </section>
            ) : null}
          </>
        ) : null}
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
        className="cdm-plan-check"
        aria-label="核对区"
        style={{
          flex: "6 1 0",
          minHeight: 96,
          overflow: "auto",
        }}
      >
        <PlanCheckPane />
      </section>
    </div>
  );
}
