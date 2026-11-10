// MessageText is the literal-text primitive for user and steering content; assistant output uses MarkdownText.

import css from './MessageText.module.css'

export function MessageText({ text, streaming }: { text: string; streaming?: boolean }) {
  return (
    <div className={css.text} data-streaming={streaming || undefined}>
      {text}
      {streaming ? <span className={css.caret} aria-hidden /> : null}
    </div>
  )
}
