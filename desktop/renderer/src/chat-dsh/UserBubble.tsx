import { MessageText } from "./vendor/primitives/MessageText";
import css from "./vendor/conversation/MessageItem.module.css";

export function UserBubble({ text }: { text: string }) {
  return (
    <div className={css.userRow} data-time-hover-root>
      <div className={css.userStack}>
        <div className={css.bubble} data-dsh-user-bubble="">
          <MessageText text={text} />
        </div>
      </div>
    </div>
  );
}
