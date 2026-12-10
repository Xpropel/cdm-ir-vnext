// What hooks.mjs serves for api/bridge.ts: a small in-memory bridge. Projects P1
// and P2 have sheets A–C; a session's events are served by sequence the way
// GET /sessions/{id}/events serves them (only what follows `after`); any call
// can be held at a gate or made to fail. Tests drive it through `backend`.
export class BridgeError extends Error {
  constructor(code, message, status = 500) {
    super(message);
    this.name = "BridgeError";
    this.code = code;
    this.status = status;
  }
}

const calls = [];
const gates = [];
const failures = [];
const sessions = new Map();
const summaries = [];
const acks = [];
const snapshots = [];
let created = 0;

function sessionOf(sessionId) {
  const session = sessions.get(sessionId);
  if (!session) throw new BridgeError("not_found", `no session ${sessionId}`, 404);
  return session;
}

function append(session, type, data, chatItem) {
  const seq = session.events.length + 1;
  session.events.push({ seq, type, data });
  if (chatItem) session.chat.push({ seq, item: chatItem });
}

function userTurn(session, text) {
  session.turn += 1;
  const turn = session.turn;
  append(session, "turn/start", { turn });
  append(session, "user/message", { turn, text }, { kind: "user", turn_id: `turn-${turn}`, text });
  session.status = "running";
}

function agentTurn(session, text, done) {
  const turn = session.turn;
  append(session, "assistant/message", { turn, text }, {
    kind: "assistant",
    turn_id: `turn-${turn}`,
    text,
    citations: [],
    stop_reason: done ? "end_turn" : "tool_use",
  });
  if (!done) return;
  append(session, "turn/end", { turn, reason: { kind: "completed" } });
  session.status = "completed";
}

const handlers = {
  listProjects: () => ({ projects: ["P1", "P2"].map((project_id) => ({ project_id, name: project_id })) }),
  getHealth: () => ({ ok: true, providers: null }),
  listProviders: () => ({ providers: [] }),
  listSheets: (projectId) => ({
    sheets: ["A", "B", "C"].map((letter) => ({
      project_id: projectId,
      drawing_id: `${projectId}-${letter}`,
      title: `${projectId} ${letter}`,
      default_kind: "sheet",
      default_region_id: null,
    })),
  }),
  listRegions: () => ({ regions: [] }),
  getReadiness3d: () => ({ ready: false, interactive: false, reason_codes: [] }),
  renderSheet: ({ drawingId }) => ({
    png_url: `/media/${drawingId}.png`,
    world_xyxy: [0, 0, 100, 100],
    pixel_size: [100, 100],
    hit_index_status: "unavailable",
  }),
  getHitIndex: () => {
    throw new BridgeError("not_found", "no hit index", 404);
  },
  listReviewFindings: () => ({ findings: [] }),
  listSessions: (projectId) => ({ sessions: summaries.filter((item) => item.project_id === projectId) }),
  getInbox: () => ({ entries: [] }),
  createSession: (body) => {
    created += 1;
    const session_id = `S${created}`;
    sessions.set(session_id, { body, turn: 0, status: "idle", events: [], chat: [] });
    return { session_id, provider: body.provider, status: "idle" };
  },
  postMessage: (sessionId, body) => {
    userTurn(sessionOf(sessionId), body.text);
    return { accepted: true };
  },
  cancelSession: (sessionId) => {
    const session = sessionOf(sessionId);
    if (session.status === "running") {
      append(session, "turn/end", { turn: session.turn, reason: { kind: "cancelled" } });
      session.status = "idle";
    }
    return { session_id: sessionId, accepted: true };
  },
  getSessionEvents: (sessionId, after) => {
    const session = sessionOf(sessionId);
    return {
      session_id: sessionId,
      status: session.status,
      head_sequence: session.events.length,
      dsh_events: session.events.filter((event) => event.seq > after),
      chat_items: session.chat.filter((entry) => entry.seq > after).map((entry) => entry.item),
    };
  },
  postUiState: (snapshot) => {
    snapshots.push(snapshot);
    return { ok: true };
  },
  postUiAck: (ack) => {
    acks.push(ack);
    return { ok: true };
  },
};

async function call(name, args) {
  calls.push({ name, args });
  const gate = gates.find((entry) => entry.name === name && entry.match(...args));
  if (gate) {
    gates.splice(gates.indexOf(gate), 1);
    gate.arrived();
    await gate.opened;
  }
  const failure = failures.find((entry) => entry.name === name && entry.match(...args));
  if (failure) throw failure.error;
  const handler = handlers[name];
  if (!handler) throw new BridgeError("not_implemented", `bridge stub has no ${name}`, 501);
  return handler(...args);
}

const endpoint = (name) => (...args) => call(name, args);

export const cancelSession = endpoint("cancelSession");
export const createSession = endpoint("createSession");
export const crossCheckPlans = endpoint("crossCheckPlans");
export const deletePlanAnnotation = endpoint("deletePlanAnnotation");
export const getHealth = endpoint("getHealth");
export const getHitIndex = endpoint("getHitIndex");
export const getInbox = endpoint("getInbox");
export const getPlanPreview = endpoint("getPlanPreview");
export const getReadiness3d = endpoint("getReadiness3d");
export const getSessionEvents = endpoint("getSessionEvents");
export const listPlanAnnotations = endpoint("listPlanAnnotations");
export const listPlanSections = endpoint("listPlanSections");
export const listPlans = endpoint("listPlans");
export const listProjectDocuments = endpoint("listProjectDocuments");
export const listProjects = endpoint("listProjects");
export const listProviders = endpoint("listProviders");
export const listRegions = endpoint("listRegions");
export const listReviewFindings = endpoint("listReviewFindings");
export const listSessions = endpoint("listSessions");
export const listSheets = endpoint("listSheets");
export const postMessage = endpoint("postMessage");
export const postUiAck = endpoint("postUiAck");
export const postUiState = endpoint("postUiState");
export const renderSheet = endpoint("renderSheet");
export const searchPlans = endpoint("searchPlans");
export const uploadPlanDocument = endpoint("uploadPlanDocument");

export const mediaUrl = (url) => String(url);
export const sceneMediaUrl = (projectId, artifactRef, extraQuery = "") => `/scene/${projectId}/${artifactRef}${extraQuery}`;

export function openUiEvents(projectId, clientId) {
  return {
    projectId,
    clientId,
    readyState: 1,
    onopen: null,
    onerror: null,
    addEventListener() {},
    close() {
      this.readyState = 2;
    },
  };
}

export const backend = {
  acks,
  snapshots,
  session: (sessionId) => sessions.get(sessionId),
  /** How many `name` calls so far matched `match`. */
  count: (name, match = () => true) => calls.filter((entry) => entry.name === name && match(...entry.args)).length,
  /**
   * The next `name` call matching `match` waits: `reached` resolves once it is
   * waiting, `release()` lets it run, `fail(error)` makes it throw instead.
   */
  hold(name, match = () => true) {
    let arrived;
    let release;
    let fail;
    const reached = new Promise((resolve) => {
      arrived = resolve;
    });
    const opened = new Promise((resolve, reject) => {
      release = resolve;
      fail = reject;
    });
    opened.catch(() => undefined);
    gates.push({ name, match, arrived, opened });
    return { reached, release: () => release(), fail: (error) => fail(error) };
  },
  /** `name` calls matching `match` throw `error` until the returned function is called. */
  failWith(name, error, match = () => true) {
    const entry = { name, error, match };
    failures.push(entry);
    return () => void failures.splice(failures.indexOf(entry), 1);
  },
  /** The agent's message in the session's current turn; `done` ends the turn. */
  agentSays(sessionId, text, { done = false } = {}) {
    agentTurn(sessionOf(sessionId), text, done);
  },
  /** A finished session of `turns` ([question, answer] pairs); returns its GET /sessions summary. */
  seedSession(sessionId, { project_id, drawing_id, turns }) {
    const session = { body: { project_id, drawing_id }, turn: 0, status: "idle", events: [], chat: [] };
    for (const [question, answer] of turns) {
      userTurn(session, question);
      agentTurn(session, answer, true);
    }
    sessions.set(sessionId, session);
    const summary = {
      session_id: sessionId,
      project_id,
      drawing_id,
      region_id: null,
      title: turns[0]?.[0] ?? "",
      first_message: turns[0]?.[0] ?? null,
      created_at: "2026-11-10T08:00:00Z",
      updated_at: "2026-11-10T08:05:00Z",
      provider: "deepseek",
      kind: "chat",
      status: session.status,
      turn_count: turns.length,
    };
    summaries.push(summary);
    return summary;
  },
};
