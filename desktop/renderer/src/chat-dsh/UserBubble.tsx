import { splitInjectedContext } from "./injectedContext";
import { MessageText } from "./vendor/primitives/MessageText";
import css from "./vendor/conversation/MessageItem.module.css";

export function UserBubble({ text }: { text: string }) {
  const { text: typed, contexts } = splitInjectedContext(text);
  return (
    <div className={css.userRow} data-time-hover-root>
      <div className={css.userStack}>
        <div className={css.bubble} data-dsh-user-bubble="">
          <MessageText text={typed} />
        </div>
        {contexts.length ? (
          <div className={css.contextChips}>
            {contexts.map((item) => (
              <span key={item.kind} className={css.contextChip} title={item.line} data-context-kind={item.kind}>
                {item.label}
              </span>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}
