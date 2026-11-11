import { useState, type ReactNode } from "react";
import { clsx } from "../../clsx";
import type { Translate } from "../../t";
import { DisclosureRow } from "../primitives/DisclosureRow";
import { StateDot } from "../primitives/StateDot";
import css from "./ToolRow.module.css";

export type ToolRowVariant = "search" | "read" | "bash" | "write" | "edit" | "code" | "others";
export type ToolRowState = "running" | "ok" | "empty" | "blocked" | "error" | "stopped";

export interface ToolRowProps {
  t: Translate;
  variant: ToolRowVariant;
  toolName?: string;
  icon: ReactNode;
  title: string;
  titleTooltip?: string | undefined;
  summary: string;
  body: string | null;
  output?: string | null;
  errorSummary?: string | null;
  statusChip?: string | null;
  /** Text shown in the chip; statusChip stays the data-envelope-status value. */
  statusLabel?: string | null;
  state: ToolRowState;
}

function leadingFor(state: ToolRowState, icon: ReactNode): ReactNode {
  switch (state) {
    case "error":
      return <StateDot state="error" />;
    case "blocked":
    case "stopped":
      return <StateDot state="warning" />;
    case "empty":
      return <StateDot state="warning" />;
    default:
      return icon;
  }
}

function stateStatus(state: ToolRowState, t: Translate): string | null {
  switch (state) {
    case "running":
      return t("row.running");
    case "error":
      return t("row.failed");
    case "empty":
      return t("row.empty");
    case "blocked":
      return t("row.blocked");
    case "stopped":
      return t("row.stopped");
    default:
      return null;
  }
}

export function ToolRow({
  t,
  variant,
  toolName,
  icon,
  title,
  titleTooltip,
  summary,
  body,
  output,
  errorSummary,
  statusChip,
  statusLabel,
  state,
}: ToolRowProps) {
  const [expanded, setExpanded] = useState(false);
  const outputText = output ?? null;
  const expandable = body !== null || outputText !== null;
  const open = expanded && expandable;
  const status = stateStatus(state, t);
  const failureLine = state === "error" ? errorSummary ?? null : null;
  const summaryText = failureLine ?? summary;
  const chip = statusChip ?? (state !== "running" && state !== "stopped" ? state : null);
  return (
    <div className={css.root} data-variant={variant} data-tool={toolName} data-state={state}>
      {status !== null && <span className={css.visuallyHidden}>{status}</span>}
      <DisclosureRow
        rowClassName={css.row}
        leadingClassName={css.leading}
        titleClassName={css.title}
        chevronClassName={css.chevron}
        icon={leadingFor(state, icon)}
        title={title}
        titleTooltip={titleTooltip}
        open={open}
        expandable={expandable}
        expandOnRowClick
        keepContentWhenOpen
        onToggle={() => setExpanded((value) => !value)}
        collapsedContent={
          <>
            {chip ? (
              <span className={css.statusChip} data-envelope-status={chip}>
                {statusLabel ?? chip}
              </span>
            ) : null}
            {summaryText !== "" && (
              <>
                <span className={css.sep} aria-hidden />
                <span className={clsx(css.summary, failureLine !== null && css.errorSummary)}>{summaryText}</span>
              </>
            )}
          </>
        }
      >
        <div className={css.bodyWrap}>
          {(body !== null || outputText !== null) && (
            <div className={css.ioCard}>
              {body !== null && (
                <div className={css.ioSection}>
                  <span className={css.ioLabel}>IN</span>
                  <span className={css.ioText} data-dsh-io="in">{body}</span>
                </div>
              )}
              {body !== null && outputText !== null && <span className={css.ioDivider} aria-hidden />}
              {outputText !== null && (
                <div className={css.ioSection}>
                  <span className={css.ioLabel}>OUT</span>
                  <span className={css.ioText} data-dsh-io="out" data-error={state === "error" || undefined}>
                    {outputText}
                  </span>
                </div>
              )}
            </div>
          )}
        </div>
      </DisclosureRow>
    </div>
  );
}
