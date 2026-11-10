import type { ChatItemToolCard } from "../api/bridge";
import { toolTitle } from "../chat-dsh/envelopeView";

export function ToolCard({ item }: { item: ChatItemToolCard }) {
  const extra = item.emitted_refs.length > 4 ? item.emitted_refs.length - 4 : 0;
  const shown = item.emitted_refs.slice(0, 4);
  return (
    <div className="cdm-tool-card">
      <div className="cdm-tool-top">
        <span className="cdm-dot" data-status={item.status} />
        <span className="cdm-tool-id" title={item.capability_id}>{toolTitle(item.capability_id)}</span>
      </div>
      {shown.length > 0 ? (
        <div className="cdm-refs">
          {shown.join(" · ")}
          {extra > 0 ? ` +${extra}` : ""}
        </div>
      ) : null}
      {item.ledger_badge ? <span className="cdm-badge">{item.ledger_badge}</span> : null}
    </div>
  );
}
