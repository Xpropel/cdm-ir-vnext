import { useEffect, useRef, useState } from "react";

/**
 * Formats an elapsed duration in ms into concise English phrasing:
 *   < 1s  -> "1s"
 *   1..59s -> "3s" / "48s"
 *   >= 60s -> "2m 15s" / "2m"
 */
export function formatDurationShort(ms: number | null | undefined): string {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "";
  const totalSec = Math.max(1, Math.round(ms / 1000));
  if (totalSec < 60) return `${totalSec}s`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
}

/**
 * Smoothly reveals incoming streaming text character-by-character at 60fps
 * instead of jumping in discrete poll chunks. Immediately returns the full
 * string whenever `streaming` is false (zero overhead for settled messages).
 */
export function useSmoothStreamText(text: string, streaming: boolean): string {
  const [shownLen, setShownLen] = useState<number>(() => (streaming ? 0 : text.length));
  const targetRef = useRef(text);
  const shownRef = useRef(streaming ? 0 : text.length);
  const rafRef = useRef<number | null>(null);

  targetRef.current = text;

  useEffect(() => {
    if (!streaming) {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      shownRef.current = text.length;
      setShownLen(text.length);
      return;
    }

    // If text shrank or reset (e.g. new block), snap back cleanly
    if (text.length < shownRef.current) {
      shownRef.current = text.length;
      setShownLen(text.length);
    }

    if (shownRef.current >= text.length) return;
    if (rafRef.current !== null) return;

    const tick = () => {
      rafRef.current = null;
      const target = targetRef.current;
      const cur = shownRef.current;
      const gap = target.length - cur;
      if (gap <= 0) return;

      // Adaptive silky step: 1-2 chars/frame when caught up (~60-90 chars/s),
      // smoothly accelerating if a large burst arrives so we never lag behind.
      let step = gap <= 8 ? 1 : gap <= 24 ? 2 : Math.min(gap, Math.ceil(gap / 8));
      let next = Math.min(target.length, cur + step);

      // Avoid splitting a UTF-16 surrogate pair (e.g. emoji)
      if (next < target.length) {
        const code = target.charCodeAt(next - 1);
        if (code >= 0xd800 && code <= 0xdbff) {
          next = Math.min(target.length, next + 1);
        }
      }

      shownRef.current = next;
      setShownLen(next);

      if (next < target.length) {
        rafRef.current = requestAnimationFrame(tick);
      }
    };

    rafRef.current = requestAnimationFrame(tick);
  }, [text, streaming]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  if (!streaming || shownLen >= text.length) return text;
  return text.slice(0, shownLen);
}
