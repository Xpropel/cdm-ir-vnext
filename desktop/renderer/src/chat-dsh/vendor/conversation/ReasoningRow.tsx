/** Assistant reasoning disclosure, independent of Tool-call presentation. */
import { useEffect, useRef, useState } from 'react'
import { DisclosureRow } from '../primitives/DisclosureRow'
import { IconThinkOutline14 } from '../primitives/icons/index'
import type { Translate } from '../../t'
import { formatDurationShort, useSmoothStreamText } from '../../useSmoothStreamText'
import a11yCss from './accessibility.module.css'
import css from './ReasoningRow.module.css'

/**
 * Render one assistant reasoning block:
 * - While running: animated shimmer "Thinking..." with a compact, silky
 *   character-by-character live preview underneath.
 * - Once finished: folds cleanly into quiet "Thought for Xs" disclosure.
 */
export function ReasoningRow({
  text,
  running,
  durationMs,
  t,
}: {
  text: string
  running: boolean
  durationMs?: number
  t: Translate
}) {
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null)
  const wasRunningRef = useRef(running)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const smoothText = useSmoothStreamText(text, running)

  // Auto-collapse smoothly the moment thinking completes unless user explicitly toggles after
  useEffect(() => {
    if (wasRunningRef.current && !running) {
      setUserExpanded(false)
    }
    wasRunningRef.current = running
  }, [running])

  const open = userExpanded !== null ? userExpanded : running && Boolean(smoothText.trim())

  useEffect(() => {
    if (running && open && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [running, open, smoothText])

  const dur = formatDurationShort(durationMs)
  const titleText = running ? 'Thinking...' : dur ? `Thought for ${dur}` : 'Thought'

  return (
    <div className={css.root} data-variant="think" data-state={running ? 'running' : 'ok'}>
      {running && <span className={a11yCss.visuallyHidden}>{t('row.running')}</span>}
      <DisclosureRow
        rowClassName={css.row}
        leadingClassName={css.leading}
        titleClassName={running ? `${css.title} ${css.shimmerText}` : css.title}
        chevronClassName={css.chevron}
        icon={<IconThinkOutline14 size={14} />}
        title={titleText}
        open={open}
        expandable
        expandOnRowClick
        onToggle={() => { setUserExpanded(prev => !(prev !== null ? prev : open)) }}
      >
        <div
          ref={bodyRef}
          className={running ? `${css.thinkBody} ${css.thinkBodyLive}` : css.thinkBody}
        >
          {smoothText}
        </div>
      </DisclosureRow>
    </div>
  )
}
