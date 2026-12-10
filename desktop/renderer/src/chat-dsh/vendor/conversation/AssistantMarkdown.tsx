import { memo } from "react";
import type { AssistantBlock } from "../../project";
import type { Translate } from "../../t";
import { useSmoothStreamText } from "../../useSmoothStreamText";
import { MarkdownText } from "../markdown/MarkdownText";
import css from "./AssistantMarkdown.module.css";
import { ReasoningRow } from "./ReasoningRow";

function SmoothMarkdownBlock({ text, streaming }: { text: string; streaming: boolean }) {
  const displayed = useSmoothStreamText(text, streaming);
  return <MarkdownText text={displayed} streaming={streaming} />;
}

export function AssistantMarkdown({
  blocks,
  streaming,
  interrupted,
  t,
}: {
  blocks: readonly AssistantBlock[];
  streaming: boolean;
  interrupted?: boolean;
  t: Translate;
}) {
  const last = blocks.length - 1;
  if (!blocks.length && !streaming && interrupted !== true) return null;
  return (
    <div className={css.root} data-dsh-assistant="" data-streaming={streaming || undefined}>
      <div className={css.body}>
        {blocks.map((block, index) => {
          if (block.kind === "reasoning") {
            return (
              <ReasoningRow
                key={index}
                text={block.text}
                running={streaming && index === last}
                durationMs={block.durationMs}
                t={t}
              />
            );
          }
          return (
            <SmoothMarkdownBlock
              key={index}
              text={block.text}
              streaming={streaming && index === last}
            />
          );
        })}
      </div>
      {interrupted ? <span className={css.stopped}>{t("message.stopped")}</span> : null}
    </div>
  );
}

export const AssistantMarkdownMemo = memo(AssistantMarkdown);
