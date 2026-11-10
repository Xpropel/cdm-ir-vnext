/** Thin Host RPC + mux SSE client. Talks to the Cadh conversation kernel loopback origin. */

export type DshEvent = {
  type?: string;
  seq?: number;
  data?: Record<string, unknown>;
};

export type MuxFrame = {
  type?: string;
  sessionId?: string;
  event?: DshEvent;
};

function hostOrigin(): string {
  const fromDesktop = window.cdmDesktop?.dshOrigin;
  if (typeof fromDesktop === "string" && fromDesktop.includes("127.0.0.1")) {
    return fromDesktop.replace(/\/$/, "");
  }
  return "http://127.0.0.1:13080";
}

function rpcId(): string {
  return crypto.randomUUID();
}

export async function dshRpc<T = unknown>(method: string, payload: Record<string, unknown> = {}): Promise<T> {
  const id = rpcId();
  const response = await fetch(`${hostOrigin()}/api/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify({ type: "client-request", rpcId: id, method, payload }),
  });
  const body = (await response.json()) as {
    rpcId?: string;
    result?: { ok?: boolean; value?: T; error?: { code?: string; message?: string } };
  };
  if (!response.ok) throw new Error(`Cadh ${method} HTTP ${response.status}`);
  const result = body.result;
  if (!result || result.ok === false) {
    const error = result?.error ?? {};
    throw new Error(`Cadh ${method} ${error.code ?? "error"}: ${error.message ?? "failed"}`);
  }
  return result.value as T;
}

export async function dshHistory(sessionId: string): Promise<DshEvent[]> {
  const page = await dshRpc<{ events?: unknown[] }>("session.history", { sessionId });
  const events: DshEvent[] = [];
  for (const item of page.events ?? []) {
    if (!item || typeof item !== "object") continue;
    const row = item as { event?: DshEvent } & DshEvent;
    events.push(row.event && typeof row.event === "object" ? row.event : row);
  }
  return events;
}

export function openDshMux(onFrame: (frame: MuxFrame) => void): () => void {
  const abort = new AbortController();
  void (async () => {
    try {
      const response = await fetch(`${hostOrigin()}/api/events.mux`, {
        headers: { accept: "text/event-stream" },
        signal: abort.signal,
      });
      if (!response.ok || !response.body) return;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, "\n");
        let split = buffer.indexOf("\n\n");
        while (split >= 0) {
          const raw = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          const data = raw
            .split("\n")
            .filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5).trimStart())
            .join("\n");
          if (data) {
            try {
              const parsed = JSON.parse(data) as { payload?: MuxFrame } & MuxFrame;
              onFrame(parsed.payload ?? parsed);
            } catch {
              /* skip malformed frame */
            }
          }
          split = buffer.indexOf("\n\n");
        }
      }
    } catch (error) {
      if (abort.signal.aborted) return;
      console.warn("dsh mux closed", error);
    }
  })();
  return () => abort.abort();
}
