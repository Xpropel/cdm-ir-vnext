import { useEffect } from "react";
import { focusPlanQuote, useApp } from "../state/store";
import type { PlanSectionCard } from "../api/bridge";

function Twist({ open }: { open: boolean }) {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true" className={open ? "cdm-twist-open" : undefined}>
      <path d="M6 4.5 11 8 6 11.5z" />
    </svg>
  );
}

function childrenOf(sections: PlanSectionCard[], parent: string | null): PlanSectionCard[] {
  return sections.filter((item) => (item.parent_path || "") === (parent || ""));
}

function SectionNode({
  section,
  sections,
}: {
  section: PlanSectionCard;
  sections: PlanSectionCard[];
}) {
  const { planActiveSectionPath, planFocusQuote } = useApp();
  const kids = childrenOf(sections, section.path);
  const active = planActiveSectionPath === section.path;
  const indent = Math.max(0, Number(section.level || 1) - 1);
  return (
    <div className="cdm-plan-section-block">
      <button
        type="button"
        className="cdm-tree-row cdm-plan-section"
        data-active={active}
        data-section-path={section.path}
        style={{ paddingLeft: 8 + indent * 10 }}
        onClick={() =>
          focusPlanQuote({
            sectionPath: section.path,
            quote: active ? planFocusQuote : null,
          })
        }
      >
        {kids.length ? <Twist open={active || kids.some((item) => item.path === planActiveSectionPath)} /> : <span />}
        <span>
          {section.path} {section.title || ""}
          <small>{section.param_count ? `${section.param_count} 条参数` : "无参数"}</small>
        </span>
      </button>
      {kids.map((child) => (
        <SectionNode key={child.path} section={child} sections={sections} />
      ))}
    </div>
  );
}

export function PlanSectionTree({ sections }: { sections: PlanSectionCard[] }) {
  const { planActiveSectionPath } = useApp();
  useEffect(() => {
    if (!planActiveSectionPath) return;
    const node = document.querySelector(`[data-section-path="${CSS.escape(planActiveSectionPath)}"]`);
    if (node instanceof HTMLElement) node.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [planActiveSectionPath]);
  const roots = childrenOf(sections, null).length
    ? childrenOf(sections, null)
    : childrenOf(sections, "");
  const fallback = roots.length ? roots : sections.filter((item) => Number(item.level || 1) === 1);
  if (!sections.length) {
    return <div className="cdm-history-empty">该方案没有章节。</div>;
  }
  return (
    <div className="cdm-plan-section-tree" aria-label="章节树">
      {(fallback.length ? fallback : sections).map((section) => (
        <SectionNode key={section.path || section.fact_ref} section={section} sections={sections} />
      ))}
    </div>
  );
}
