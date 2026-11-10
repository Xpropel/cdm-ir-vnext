import type { BridgeError } from "../api/bridge";

export const REPORT_RETRY_BASE_MS = 500;
export const REPORT_RETRY_MAX_MS = 5000;

type TimerHost = {
  setTimeout(fn: () => void, ms: number): number;
  clearTimeout(id: number): void;
};

export type ReportRetry = {
  /** Arms one retry after the next backoff step and returns the delay used. */
  scheduleRetry(run: () => void): number;
  /** Disarms the pending retry; the backoff streak is kept for the next failure. */
  cancel(): void;
  /** A delivered snapshot ends the failure streak; the next failure starts at the base delay. */
  reset(): void;
  pending(): boolean;
};

/**
 * Backoff policy for re-posting a failed ui/state snapshot: 0.5s doubling to a
 * 5s cap. There is at most one armed retry — a fresh snapshot supersedes it
 * (the new post already carries newer state than the retry would), and only a
 * successful post resets the delay, so consecutive failures keep escalating
 * even when new state arrives between them.
 */
export function createReportRetry(host: TimerHost = window): ReportRetry {
  let timer: number | null = null;
  let delayMs = 0;
  const disarm = (): void => {
    if (timer !== null) host.clearTimeout(timer);
    timer = null;
  };
  return {
    scheduleRetry(run: () => void): number {
      disarm();
      delayMs = delayMs === 0 ? REPORT_RETRY_BASE_MS : Math.min(delayMs * 2, REPORT_RETRY_MAX_MS);
      timer = host.setTimeout(() => {
        timer = null;
        run();
      }, delayMs);
      return delayMs;
    },
    cancel: disarm,
    reset(): void {
      delayMs = 0;
    },
    pending(): boolean {
      return timer !== null;
    },
  };
}

// instanceof would need a value import of BridgeError, which drags the whole
// bridge module into the node test runner; the constructor stamps the name.
function isBridgeError(error: unknown): error is BridgeError {
  return error instanceof Error && error.name === "BridgeError";
}

/**
 * A bridge older than ui/state 1.3.0 answers the finding_overlay block with a
 * 400 naming the field or the schema version. Backoff would replay that
 * forever, so the caller drops to 1.2.0 instead of retrying.
 */
export function isUiStateSchemaRejection(error: unknown): boolean {
  if (!isBridgeError(error) || error.status !== 400) return false;
  return /finding_overlay|schema_version/.test(error.message);
}

/**
 * Failure reason for the client log. Keeps the HTTP status and the bridge's
 * response text (envelope error message) so a 400 rejection is diagnosable
 * from client.jsonl, plus the request id for joining with bridge-access.jsonl.
 */
export function describeUiStateError(error: unknown): string {
  if (isBridgeError(error)) {
    return `POST /ui/state ${error.status} ${error.code}: ${error.message} (request_id=${error.request_id})`;
  }
  if (error instanceof Error) {
    return `POST /ui/state failed: ${error.name}: ${error.message}`;
  }
  return `POST /ui/state failed: ${String(error)}`;
}
