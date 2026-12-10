export type ErrorCode =
  | "bad_request"
  | "not_found"
  | "path_escape"
  | "busy"
  | "render_failed"
  | "renderer_unavailable"
  | "session_busy"
  | "unknown_skill"
  | "unknown_playbook"
  | "bind_failed"
  | "internal";

export type EnvelopeOk<T> = {
  ok: true;
  request_id: string;
  result: T;
};

export type EnvelopeErr = {
  ok: false;
  request_id: string;
  error: {
    type: string;
    code: ErrorCode | string;
    message: string;
  };
};

export type Envelope<T> = EnvelopeOk<T> | EnvelopeErr;

export type HealthProviders = Record<string, boolean>;

export type ProviderKind = "scripted" | "cli" | "deepseek" | "openai_compat";

export type ProviderCatalogItem = {
  id: string;
  display_name: string;
  kind: ProviderKind;
  available: boolean;
  model?: string;
  vendor_group?: string;
  reasoning_efforts?: string[];
  default_reasoning_effort?: string | null;
};

export type CustomProviderRecord = {
  id: string;
  display_name: string;
  base_url: string;
  model: string;
  timeout_seconds: number;
  api_key_ref: string;
  kind: "openai_compat";
};

export type CredentialSlot = {
  id: string;
  present: boolean;
  fingerprint: string;
};

export const PROVIDERS_CHANGED_EVENT = "cdm-providers-changed";

export function notifyProvidersChanged(): void {
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
}

export type HealthResult = {
  service: "cdm-ir-desktop-bridge";
  version: string;
  python: string;
  bind: string;
  outputs_dir: string;
  runtime_dir: string;
  matplotlib: boolean;
  providers?: HealthProviders;
  agent_kernel?: "legacy" | "dsh";
  agent_kernel_requested?: "legacy" | "dsh";
  agent_kernel_fallback_reason?: string | null;
  observability?: { request_id_header?: boolean };
};

export type ProjectSummary = {
  project_id: string;
  title: string;
  disciplines: string[];
  sheet_count: number;
  working_set_count: number;
  preview_png_count: number;
  has_presenter_view: boolean;
  has_building_model: boolean;
  readonly_root: string;
};

export type ProjectsResult = {
  outputs_dir: string;
  projects: ProjectSummary[];
};

export type SheetDefaultKind = "working_set" | "sheet" | "unavailable";

export type SheetSummary = {
  drawing_id: string;
  sheet_ref: string;
  title: string;
  entity_count: number;
  scale_factor: number;
  has_sheet_png: boolean;
  working_set_count: number;
  default_kind: SheetDefaultKind;
  default_region_id: string | null;
  /** Title-block sheet number ("6/33"); not every bridge sends it. */
  title_block_drawing_number?: string | null;
};

export type SheetsResult = {
  project_id: string;
  sheets: SheetSummary[];
};

export type InboxCategory = "dwg" | "reference";

export type InboxEntry = {
  entry_id: string;
  stored_name: string;
  category: InboxCategory;
  bytes: number;
  received_at: string;
  kind?: string;
  title?: string;
  status?: string;
  media_type?: string;
};

export type InboxResult = {
  project_id: string;
  entries: InboxEntry[];
};

export type RegionSummary = {
  region_id: string;
  label: string;
  geometry_relpath: string;
  in_count: number;
};

export type RegionsResult = {
  project_id: string;
  drawing_id: string;
  regions: RegionSummary[];
};

export type RenderKind = "sheet" | "working_set";
export type RenderSource = "compiler_preview" | "shower_cache" | "presenter_cache";
export type RenderDpi = 72 | 96 | 150 | 300;

export type HitIndexStatus = "ready" | "unavailable" | "pending";

export type RenderResult = {
  project_id: string;
  drawing_id: string;
  kind: RenderKind;
  region_id: string | null;
  dpi: number;
  source: RenderSource;
  pixel_size: [number, number];
  png_url: string;
  cache_hit: boolean;
  world_xyxy: [number, number, number, number];
  hit_index_status?: HitIndexStatus;
};

export type Capability = {
  id: string;
  version: string;
  category: string;
  read_only: boolean;
  deterministic: boolean;
  risk: string;
  purpose: string;
  enabled: boolean;
};

export type Skill = {
  skill_id: string;
  version: string;
  layer: string;
  title: string;
  applies_to: {
    disciplines: string[];
    object_types: string[];
  };
};

export type Playbook = {
  id: string;
  version: string;
  title: string;
  default_skill_ids: string[];
};

export type PlaybooksResult = {
  playbooks: Playbook[];
};

export type SessionProvider = string;

export type CreateSessionBody = {
  project_id: string;
  drawing_id: string;
  /** Working-set region only; null for a full-sheet view. */
  region_id?: string | null;
  skill_ids?: string[];
  allowed_object_types?: string[];
  provider?: SessionProvider | "live";
  reasoning_effort?: string | null;
  timeout_seconds?: number;
  import_ground?: boolean;
};

export type SessionResult = {
  session_id: string;
  project_id: string;
  runtime_root: string;
  project_ref: string;
  provider: string;
  reasoning_effort?: string | null;
  skill_ids: string[];
  status: "idle";
  timeout_seconds?: number;
};

export type PostMessageBody = {
  text: string;
  provider?: SessionProvider;
  reasoning_effort?: string | null;
  timeout_seconds?: number;
};

export type SessionStatus = "idle" | "running" | "completed" | "failed";

export type SessionSummary = {
  session_id: string;
  project_id: string;
  drawing_id: string;
  region_id: string | null;
  title: string;
  first_message: string | null;
  created_at: string;
  updated_at: string;
  provider: string;
  kind: "chat" | string;
  status: SessionStatus;
  turn_count: number;
};

export type SessionsResult = {
  sessions: SessionSummary[];
};

export type MessageResult = {
  session_id: string;
  turn_id: string;
  status: "running";
};

export type StopReason =
  | "completed"
  | "evidence_insufficient"
  | "tool_failed"
  | "conflict_unresolved"
  | "human_review_required"
  | "budget_exceeded"
  | null;

export type LedgerEvent = {
  event_id: string;
  session_id: string;
  sequence: number;
  turn_id: string;
  step_id: string;
  event_type: string;
  timestamp: string;
  payload: Record<string, unknown>;
  previous_event_hash: string;
  event_hash: string;
};

export type ToolCardStatus = "running" | "ok" | "failed";

export type ChatItemUser = {
  kind: "user";
  turn_id: string;
  text: string;
};

export type ChatItemToolCard = {
  kind: "tool_card";
  turn_id: string;
  call_id: string;
  capability_id: string;
  status: ToolCardStatus;
  emitted_refs: string[];
  ledger_badge: string | null;
  sequence: number;
};

export type ChatItemAssistant = {
  kind: "assistant";
  turn_id: string;
  text: string;
  citations: unknown[];
  stop_reason: string;
};

export type ChatItemSystem = {
  kind: "system";
  turn_id?: string;
  text?: string;
};

export type ChatItemDisplayNotice = {
  kind: "display_notice";
  turn_id: string;
  call_id: string;
  request_id: string;
  text: string;
  sequence: number;
};

export type ChatItem =
  | ChatItemUser
  | ChatItemToolCard
  | ChatItemAssistant
  | ChatItemSystem
  | ChatItemDisplayNotice;

export type UiViewMode = "2d" | "3d" | "playbook";
export type UiRenderKind = "working_set" | "sheet" | "unavailable";
export type UiAckStatus = "applied" | "failed";
export type UiCommandStatus = "accepted" | "applied" | "failed" | "blocked";

export type UiViewport = {
  zoom: number;
  pan_x: number;
  pan_y: number;
};

export type UiReadiness3d = {
  ready: boolean;
  interactive: boolean;
  reason_codes: string[];
};

export type UiLastCommand = {
  request_id: string;
  status: UiCommandStatus;
  reason_code?: string | null;
};

export type InteractionMode = "shower" | "interactor";
export type DisplayMode = "shower" | "interactor" | "building";
export type InteractionTool = "pick" | "box";

export type UiActiveObject = {
  object_id: string;
  object_namespace: "cad_entity" | "scene_object";
  drawing_id: string;
  region_id?: string | null;
  handle?: string | null;
  instance_id?: string | null;
  dxf?: string | null;
  kind?: "stroke" | "fill" | "text" | "dimension" | "solid";
  bbox?: [number, number, number, number] | null;
  /**
   * Where the user actually clicked, in world coordinates. An axis line's bbox
   * spans the whole run, so its centre is not a place anyone clicked — on the
   * structure-main sheets it sits up to 48 grid bays from the click. Grid
   * adoption in selection_resolve.py has no other anchor to measure against and
   * names the wrong intersection when it has to fall back to that centre.
   */
  point?: [number, number] | null;
  label?: string | null;
  fact_ref?: null;
  scene_object_id?: string | null;
  solid_id?: string | null;
  building_object_ids?: string[];
};

export type UiSelectionRegion = {
  xmin: number;
  ymin: number;
  xmax: number;
  ymax: number;
  frame: "world";
  drawing_id?: string | null;
  region_id?: string | null;
  render_kind?: "working_set" | "sheet";
};

export type UiStateSchemaVersion = "1.0.0" | "1.1.0" | "1.2.0" | "1.3.0";

export type UiPlanCheckPointer = {
  plan_filename: string | null;
  inbox_entry_id: string | null;
  finding_count: number;
  p0_count: number;
  active_finding_id: string | null;
};

/** 1.3.0 pointer block: ids only, never finding content. */
export type UiFindingOverlayPointer = {
  drawing_id: string;
  visible: boolean;
  shown_finding_ids: string[];
  active_finding_id: string | null;
  revealed_request_id: string | null;
};

export type UiStateSnapshot = {
  schema_version: UiStateSchemaVersion;
  client_id: string;
  session_ref?: string | null;
  project_id: string;
  connected: boolean;
  view_mode: UiViewMode;
  drawing_id: string | null;
  region_id?: string | null;
  render_kind?: UiRenderKind;
  sheet_title?: string | null;
  viewport?: UiViewport;
  readiness_3d?: UiReadiness3d;
  last_command?: UiLastCommand | null;
  rotation?: 0 | 90 | 180 | 270;
  display_mode?: DisplayMode;
  interaction_mode: InteractionMode;
  interaction_tool: InteractionTool;
  active_object: UiActiveObject | null;
  selection_region: UiSelectionRegion | null;
  updated_at: string;
  plan_check?: UiPlanCheckPointer | null;
  finding_overlay?: UiFindingOverlayPointer | null;
};

export type HitIndexResult = {
  schema_version: string;
  project_id: string;
  drawing_id: string;
  kind: string;
  region_id: string | null;
  dpi: number;
  source: string;
  cache_key: string;
  view_xyxy: [number, number, number, number];
  pixel_size: [number, number];
  y_axis: string;
  coordinate_frame: string;
  pick_pad_world: number;
  alignment: "render_view" | "unavailable" | string;
  entities: Array<{
    object_id: string;
    handle: string | null;
    instance_id: string | null;
    dxf: string | null;
    kind: string;
    bbox: [number, number, number, number];
  }>;
};

export type FindingSeverity = "critical" | "high" | "medium" | "low";

export type FindingCategory =
  | "drawing_conflict"
  | "missing_in_plan"
  | "scope_mismatch"
  | "plan_internal"
  | "needs_confirmation";

/** DWG world [xmin, ymin, xmax, ymax], y up: the presenter-view / hit-index frame. */
export type WorldBox = [number, number, number, number];

export type ReviewFindingEvidence = {
  drawing_id: string;
  drawing_title?: string | null;
  drawing_number?: string | null;
  handles?: string[];
  note?: string | null;
  boxes?: WorldBox[];
};

/** A model recognition behind a finding's cited handles: code-verified ("verified") or a clue ("unverified"). */
export type ReviewFindingAssistBasis = {
  status: "verified" | "unverified" | string;
  label?: string | null;
  category?: string | null;
  mark?: string | null;
  drawing_id?: string | null;
};

/**
 * A review finding as reveal_findings carries it. The findings route returns
 * the same fields plus inbox_entry_id, recorded_at, status, evidence and,
 * when stamped, assist_basis.
 */
export type ReviewFindingItem = {
  finding_id: string;
  label: string;
  title: string;
  severity: FindingSeverity | string;
  category: FindingCategory | string;
  reason?: string | null;
  suggestion?: string | null;
  plan_quote?: string | null;
  plan_section?: string | null;
  plan_title?: string | null;
  boxes?: WorldBox[];
  inbox_entry_id?: string | null;
  recorded_at?: string | null;
  status?: "open" | "withdrawn" | string;
  evidence?: ReviewFindingEvidence[];
  assist_basis?: ReviewFindingAssistBasis[];
};

export type ReviewFindingsResult = {
  project_id: string;
  drawing_id?: string | null;
  findings: ReviewFindingItem[];
};

export type RevealOverlayMode = "replace" | "append";

export type DisplayCommand = {
  action:
    | "show_sheet"
    | "show_scene"
    | "rotate_view"
    | "reset_view"
    | "set_display_mode"
    | "show_plan_check"
    | "reveal_findings"
    | string;
  request_id: string;
  session_ref?: string | null;
  turn_id?: string;
  call_id?: string;
  project_id?: string;
  drawing_id?: string | null;
  region_id?: string | null;
  view_mode?: UiViewMode;
  render_kind?: "working_set" | "sheet";
  artifact_ref?: string | null;
  scene_scope?: string | null;
  /** building_object_id to focus after the scene loads (object-scope show_scene). */
  focus?: string | null;
  fit?: boolean;
  angle?: 0 | 90 | 180 | 270;
  delta?: 90;
  mode?: DisplayMode;
  resolved_title?: string | null;
  drawing_number?: string | null;
  highlight?: {
    query_text: string;
    object_ids?: string[];
    fit?: boolean;
  };
  plan_filename?: string | null;
  stored_name?: string | null;
  original_name?: string | null;
  inbox_entry_id?: string | null;
  findings?: PlanFindingCard[];
  summary_counts?: PlanCheckCounts | null;
  issue_only?: boolean;
  items?: ReviewFindingItem[];
  focus_finding_id?: string | null;
  focus_bbox?: WorldBox | null;
  /** reveal_findings only. Never `mode`: set_display_mode owns that key. */
  overlay_mode?: RevealOverlayMode;
};

export type UiStatePostResult = {
  accepted: boolean;
  updated_at: string;
};

export type UiAckResult = {
  request_id: string;
  status: UiAckStatus;
};

export type DshSessionEvent = {
  type?: string;
  seq?: number;
  time?: number;
  data?: Record<string, unknown>;
};

export type EventsResult = {
  session_id: string;
  status: SessionStatus;
  stop_reason: StopReason;
  head_sequence: number;
  events: LedgerEvent[];
  chat_items: ChatItem[];
  dsh_events?: DshSessionEvent[];
};

export type PlaybookRunBody = {
  project_id: string;
  playbook_id: string;
  drawing_id: string;
  search_text: string;
  import_ground?: boolean;
};

export type PlaybookRunAccepted = {
  session_id: string;
  playbook_id: string;
  status: "running";
};

export type PlaybookRunFinished = {
  session_id: string;
  playbook_id: string;
  stop_reason: string;
  committed_refs: string[];
  draft: unknown | null;
  card: unknown | null;
};

export type PlaybookRunResult = PlaybookRunAccepted | PlaybookRunFinished;

export type Readiness3D = {
  ready: boolean;
  has_building_model: boolean;
  has_l7_geometry: boolean;
  artifact_kind: "matplotlib_png_views" | string;
  interactive: boolean;
  reason_codes: string[];
  producer: string;
  note: string;
};

export type ProjectObject = Record<string, unknown>;

export class BridgeError extends Error {
  readonly request_id: string;
  readonly code: string;
  readonly type: string;
  readonly status: number;

  constructor(envelope: EnvelopeErr, status: number) {
    super(envelope.error.message);
    this.name = "BridgeError";
    this.request_id = envelope.request_id;
    this.code = envelope.error.code;
    this.type = envelope.error.type;
    this.status = status;
  }
}

export function getBridgeOrigin(): string {
  const fromDesktop = window.cdmDesktop?.bridgeOrigin;
  if (fromDesktop) return fromDesktop.replace(/\/$/, "");
  const fromEnv = import.meta.env.VITE_BRIDGE_ORIGIN;
  if (typeof fromEnv === "string" && fromEnv) return fromEnv.replace(/\/$/, "");
  return "http://127.0.0.1:18765";
}

function assertLoopback(origin: string): URL {
  const url = new URL(origin);
  if (url.hostname !== "127.0.0.1" && url.hostname !== "localhost") {
    throw new Error("renderer may only fetch 127.0.0.1");
  }
  return url;
}

function encodeSeg(value: string): string {
  return encodeURIComponent(value);
}

function query(params: Record<string, string | number | null | undefined>): string {
  const usp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    usp.set(key, String(value));
  }
  const text = usp.toString();
  return text ? `?${text}` : "";
}

// --- request id correlation ------------------------------------------------
// Every api() call gets a client-generated id. When the running bridge
// advertises support (health.observability.request_id_header), the id is sent
// as X-Request-Id so bridge-access.jsonl / bridge-app.log / client.jsonl all
// share one id per interaction. The capability probe exists because older
// bridges only allow Content-Type in CORS preflight — sending the header
// unconditionally would break every call against a not-yet-restarted bridge.

let lastRequestId = "";
let requestIdHeaderMode: "unknown" | "on" | "off" = "unknown";
let requestIdProbe: Promise<void> | null = null;
let requestIdProbeAt = 0;
const REQUEST_ID_REPROBE_MS = 5 * 60_000;

function createRequestId(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
}

/** Most recent bridge request id; errorReporter stamps entries with it. */
export function getLastRequestId(): string {
  return lastRequestId;
}

function probeRequestIdSupport(origin: string): void {
  if (requestIdHeaderMode === "on" || requestIdProbe) return;
  const now = Date.now();
  if (requestIdHeaderMode === "off" && now - requestIdProbeAt < REQUEST_ID_REPROBE_MS) return;
  requestIdProbeAt = now;
  requestIdProbe = fetch(`${origin}/health`, { headers: { Accept: "application/json" } })
    .then(async (response) => {
      const envelope = (await response.json()) as Envelope<HealthResult>;
      const supported = envelope.ok && envelope.result.observability?.request_id_header === true;
      requestIdHeaderMode = supported ? "on" : "off";
    })
    .catch(() => {
      requestIdHeaderMode = "off";
    })
    .finally(() => {
      requestIdProbe = null;
    });
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const origin = getBridgeOrigin();
  assertLoopback(origin);
  probeRequestIdSupport(origin);
  const requestId = createRequestId();
  // Remembered before the fetch so a request that never returns (timeout,
  // dead bridge) still correlates with the error report that follows it.
  lastRequestId = requestId;
  const response = await fetch(`${origin}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(requestIdHeaderMode === "on" ? { "X-Request-Id": requestId } : {}),
      // FormData bodies must keep the browser's multipart boundary header.
      ...(typeof init?.body === "string" ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  const envelope = (await response.json()) as Envelope<T>;
  // The server echoes our id when the header was sent; otherwise adopt its
  // generated id so reports still line up with the access log.
  if (envelope.request_id) lastRequestId = envelope.request_id;
  if (!envelope.ok) throw new BridgeError(envelope, response.status);
  return envelope.result;
}

export function mediaUrl(pngUrl: string): string {
  if (pngUrl.startsWith("http://127.0.0.1") || pngUrl.startsWith("http://localhost")) {
    assertLoopback(pngUrl);
    return pngUrl;
  }
  return `${getBridgeOrigin()}${pngUrl}`;
}

export function planAnnotationUrl(projectId: string, storedName: string): string {
  const origin = getBridgeOrigin();
  assertLoopback(origin);
  if (!storedName.toLowerCase().endsWith(".docx") || storedName.includes("/") || storedName.includes("\\")) {
    throw new Error("illegal plan annotation filename");
  }
  return `${origin}/api/v1/projects/${encodeSeg(projectId)}/artifacts/plan-annotations/${encodeSeg(storedName)}`;
}

const RENDER3D_PREFIX = "artifact:render3d:shower-3d@1.0.0:";

export function sceneMediaUrl(projectId: string, artifactRef: string, extraQuery?: string): string {
  if (!artifactRef.startsWith(RENDER3D_PREFIX)) {
    throw new Error("scene artifact_ref must be artifact:render3d:shower-3d@1.0.0:…");
  }
  const stem = artifactRef.slice(RENDER3D_PREFIX.length);
  if (!stem || !/^[A-Za-z0-9._@#-]+$/.test(stem) || stem.includes("..")) {
    throw new Error("illegal scene artifact stem");
  }
  const origin = getBridgeOrigin();
  assertLoopback(origin);
  const base = `${origin}/api/v1/media/${encodeSeg(projectId)}/scene/${encodeSeg(stem)}/index.html`;
  return extraQuery ? `${base}${extraQuery.startsWith("?") ? extraQuery : `?${extraQuery}`}` : base;
}

export function getHealth(): Promise<HealthResult> {
  return api<HealthResult>("/health");
}

export type ProviderHealthEntry = {
  id: string;
  available: boolean;
  reason?: string;
  checked_at?: string;
  latency_ms?: number;
};

export type ProvidersHealthResult = {
  status: "pending" | "ready";
  probed_at: string | null;
  providers: ProviderHealthEntry[];
  available: Record<string, boolean>;
};

export type ProviderCatalogResult = {
  providers: ProviderCatalogItem[];
  source?: string;
  health_status?: "pending" | "ready";
  probed_at?: string | null;
};

export function availableProviders(items: ProviderCatalogItem[]): ProviderCatalogItem[] {
  return items.filter((item) => item.available !== false);
}

export function getProvidersHealth(refresh = false): Promise<ProvidersHealthResult> {
  return api<ProvidersHealthResult>(
    `/api/v1/providers/health${query({ refresh: refresh ? 1 : undefined })}`,
  );
}

export function listProviders(): Promise<ProviderCatalogResult> {
  return api<ProviderCatalogResult>("/api/v1/providers");
}

export function listSettingsProviders(): Promise<{
  schema_version: string;
  providers: CustomProviderRecord[];
}> {
  return api<{ schema_version: string; providers: CustomProviderRecord[] }>(
    "/api/v1/settings/providers",
  );
}

export function saveSettingsProvider(body: {
  id: string;
  display_name?: string;
  base_url: string;
  model?: string;
  timeout_seconds?: number;
  api_key?: string;
  api_key_ref?: string;
  kind?: "openai_compat";
}): Promise<CustomProviderRecord> {
  return api<CustomProviderRecord>("/api/v1/settings/providers", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function deleteSettingsProvider(id: string): Promise<{ id: string; deleted: boolean }> {
  return api<{ id: string; deleted: boolean }>(
    `/api/v1/settings/providers/${encodeSeg(id)}`,
    { method: "DELETE" },
  );
}

export function listCredentialSlots(): Promise<{ slots: CredentialSlot[] }> {
  return api<{ slots: CredentialSlot[] }>("/api/v1/settings/credentials");
}

export function saveCredentialSlot(
  slot: string,
  apiKey: string,
): Promise<{ slot: string; saved: true; fingerprint: string }> {
  return api<{ slot: string; saved: true; fingerprint: string }>("/api/v1/settings/credentials", {
    method: "POST",
    body: JSON.stringify({ slot, api_key: apiKey }),
  });
}

export function listProjects(): Promise<ProjectsResult> {
  return api<ProjectsResult>("/api/v1/projects");
}

export function listSheets(projectId: string): Promise<SheetsResult> {
  return api<SheetsResult>(`/api/v1/projects/${encodeSeg(projectId)}/sheets`);
}

export function getInbox(projectId: string): Promise<InboxResult> {
  return api<InboxResult>(`/api/v1/projects/${encodeSeg(projectId)}/inbox`);
}

/** The inbox manifest row register_inbox_bytes returns. */
export type InboxUploadResult = {
  entry_id: string;
  kind: string;
  stored_name: string;
  original_name?: string;
  title?: string;
  bytes: number;
  received_at: string;
  status: string;
  media_type?: string;
  sha256?: string;
};

export function uploadPlanDocument(projectId: string, file: File): Promise<InboxUploadResult> {
  const form = new FormData();
  form.append("file", file, file.name);
  return api<InboxUploadResult>(`/api/v1/projects/${encodeSeg(projectId)}/inbox`, {
    method: "POST",
    body: form,
  });
}

export type PlanIntakeStatus = "ingested" | "pending" | "failed";

export type ProjectPlanDocument = {
  inbox_entry_id: string;
  original_name?: string | null;
  stored_name?: string | null;
  title?: string | null;
  sha256?: string | null;
  bytes?: number | null;
  received_at?: string | null;
  media_type?: string | null;
  intake_status?: PlanIntakeStatus | string | null;
  intake_error?: string | null;
  section_count?: number | null;
  paragraph_count?: number | null;
  table_count?: number | null;
  image_count?: number | null;
  images_transcribed?: boolean;
  fact_ref?: string | null;
};

export type ProjectDocumentsResult = {
  plans: ProjectPlanDocument[];
  drawing_set?: { sheet_count?: number; hint?: string } | null;
  counts?: { plans?: number; ingested?: number } | null;
};

export function listProjectDocuments(projectId: string): Promise<ProjectDocumentsResult> {
  return api<ProjectDocumentsResult>(`/api/v1/projects/${encodeSeg(projectId)}/documents`);
}

/** Open findings; without a drawing id every finding comes back, grouped by evidence[].drawing_id. */
export function listReviewFindings(
  projectId: string,
  drawingId?: string | null,
): Promise<ReviewFindingsResult> {
  return api<ReviewFindingsResult>(
    `/api/v1/projects/${encodeSeg(projectId)}/review/findings${query({
      drawing_id: drawingId ?? undefined,
      status: "open",
    })}`,
  );
}

export function listRegions(projectId: string, drawingId: string): Promise<RegionsResult> {
  return api<RegionsResult>(
    `/api/v1/projects/${encodeSeg(projectId)}/sheets/${encodeSeg(drawingId)}/regions`,
  );
}

export function renderSheet(args: {
  projectId: string;
  drawingId: string;
  kind?: RenderKind;
  regionId?: string | null;
  dpi?: RenderDpi;
}): Promise<RenderResult> {
  return api<RenderResult>(
    `/api/v1/projects/${encodeSeg(args.projectId)}/sheets/${encodeSeg(args.drawingId)}/render${query({
      kind: args.kind,
      region_id: args.regionId ?? undefined,
      dpi: args.dpi ?? 96,
    })}`,
  );
}

export function getHitIndex(args: {
  projectId: string;
  drawingId: string;
  kind?: RenderKind;
  regionId?: string | null;
  dpi?: RenderDpi;
}): Promise<HitIndexResult> {
  return api<HitIndexResult>(
    `/api/v1/projects/${encodeSeg(args.projectId)}/sheets/${encodeSeg(args.drawingId)}/hit-index${query({
      kind: args.kind,
      region_id: args.regionId ?? undefined,
      dpi: args.dpi ?? 96,
    })}`,
  );
}

export function listCapabilities(projectId: string): Promise<Capability[]> {
  return api<Capability[]>(`/api/v1/capabilities${query({ project_id: projectId })}`);
}

export function listSkills(): Promise<Skill[]> {
  return api<Skill[]>("/api/v1/skills");
}

export function listPlaybooks(): Promise<PlaybooksResult> {
  return api<PlaybooksResult>("/api/v1/playbooks");
}

export async function listSessions(projectId?: string): Promise<SessionsResult> {
  const result = await api<SessionsResult | SessionSummary[]>(
    `/api/v1/sessions${query({ project_id: projectId, kind: "chat" })}`,
  );
  if (Array.isArray(result)) return { sessions: result };
  if (!result || !Array.isArray(result.sessions)) return { sessions: [] };
  return result;
}

export function createSession(body: CreateSessionBody): Promise<SessionResult> {
  return api<SessionResult>("/api/v1/sessions", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function postMessage(sessionId: string, body: PostMessageBody): Promise<MessageResult> {
  return api<MessageResult>(`/api/v1/sessions/${encodeSeg(sessionId)}/messages`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function cancelSession(sessionId: string): Promise<{ session_id: string; accepted: boolean }> {
  return api<{ session_id: string; accepted: boolean }>(
    `/api/v1/sessions/${encodeSeg(sessionId)}/cancel`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

export function getSessionEvents(sessionId: string, afterSequence = 0): Promise<EventsResult> {
  return api<EventsResult>(
    `/api/v1/sessions/${encodeSeg(sessionId)}/events${query({ after_sequence: afterSequence })}`,
  );
}

export function runPlaybook(body: PlaybookRunBody): Promise<PlaybookRunResult> {
  return api<PlaybookRunResult>("/api/v1/playbooks/run", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function listObjects(projectId: string): Promise<ProjectObject[]> {
  return api<ProjectObject[]>(`/api/v1/projects/${encodeSeg(projectId)}/objects`);
}

export function getReadiness3d(projectId: string): Promise<Readiness3D> {
  return api<Readiness3D>(`/api/v1/projects/${encodeSeg(projectId)}/readiness/3d`);
}

export function postUiState(
  snapshot: UiStateSnapshot,
  init?: { keepalive?: boolean },
): Promise<UiStatePostResult> {
  return api<UiStatePostResult>("/api/v1/ui/state", {
    method: "POST",
    body: JSON.stringify(snapshot),
    keepalive: init?.keepalive,
  });
}

export function getUiState(projectId: string): Promise<UiStateSnapshot | null> {
  return api<UiStateSnapshot | null>(`/api/v1/ui/state${query({ project_id: projectId })}`);
}

export function postUiAck(body: {
  request_id: string;
  client_id: string;
  status: UiAckStatus;
  reason_code: string | null;
}): Promise<UiAckResult> {
  return api<UiAckResult>("/api/v1/ui/ack", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function openUiEvents(projectId: string, clientId: string): EventSource {
  const origin = getBridgeOrigin();
  assertLoopback(origin);
  return new EventSource(
    `${origin}/api/v1/ui/events${query({ project_id: projectId, client_id: clientId })}`,
  );
}

export type PlanEnvelopeStatus = "ok" | "empty" | "truncated" | "error";

export type PlanToolEnvelope<T> = {
  ok: boolean;
  status: PlanEnvelopeStatus;
  capability_id: string;
  summary: string;
  data: T;
  counts?: { total?: number; returned?: number; truncated?: boolean };
  warnings?: string[];
  error?: { code: string; message: string; recovery_hint?: string } | null;
};

export type PlanDocumentCard = {
  inbox_entry_id: string;
  title?: string | null;
  stored_name?: string | null;
  original_name?: string | null;
  media_type?: string | null;
  parse_status?: string | null;
  section_count?: number | null;
  param_count?: number | null;
  fact_ref?: string | null;
};

export type PlanSectionCard = {
  path: string;
  title?: string | null;
  level?: number | null;
  parent_path?: string | null;
  param_count?: number | null;
  fact_ref?: string | null;
};

export type PlanHitCard = {
  match?: "param" | "body" | string | null;
  fact_ref?: string | null;
  member_id_norm?: string | null;
  param_type?: string | null;
  quote?: string | null;
  section_path?: string | null;
  section?: string | null;
  paragraph_id?: string | null;
  inbox_entry_id?: string | null;
  images_after?: boolean | null;
  uncertain?: boolean | null;
  confidence?: number | null;
};

export type PlanFindingStatus =
  | "consistent"
  | "deviation"
  | "missing_in_drawing"
  | "missing_in_plan";

export type PlanFindingSeverity = "P0" | "P1" | "P2" | "insufficient";

export type PlanFindingVerdict =
  | "plan_issue"
  | "drawing_stronger"
  | "aligned"
  | "insufficient"
  | "unaligned_summary";

export type PlanWeakerSide = "plan" | "drawing" | "none";

export type PlanAlignKey = {
  complete?: boolean;
  storey_id?: string | null;
  axis_ref?: string | string[] | null;
  member_id_norm?: string | null;
  param_type?: string | null;
};

export type PlanCheckCountKey = PlanFindingStatus | "p0" | "p1" | "p2" | "insufficient";

export type PlanCheckCounts = Partial<Record<PlanCheckCountKey, number>>;

export type PlanValueCard = {
  raw?: unknown;
  norm?: unknown;
  unit?: string | null;
};

export type PlanFindingCard = {
  finding_id: string;
  status: PlanFindingStatus | string;
  member_id_norm?: string | null;
  param_type?: string | null;
  plan_value?: PlanValueCard | null;
  drawing_value?: PlanValueCard | null;
  tolerance_ref?: string | null;
  plan_ref?: {
    fact_ref?: string | null;
    section_path?: string | null;
    char_start?: number | null;
    char_end?: number | null;
    quote?: string | null;
  } | null;
  ground_ref?: {
    fact_ref?: string | null;
    fact_kind?: string | null;
    drawing_id?: string | null;
    sheet_ref?: string | null;
    region_id?: string | null;
    bbox?: [number, number, number, number] | number[] | null;
  } | null;
  locate?: {
    drawing_id?: string | null;
    region_id?: string | null;
    highlight_query?: string | null;
  } | null;
  warnings?: string[];
  severity?: PlanFindingSeverity | string | null;
  verdict?: PlanFindingVerdict | string | null;
  weaker_side?: PlanWeakerSide | string | null;
  align?: PlanAlignKey | null;
  note?: string | null;
};

export type PlanListData = {
  documents?: PlanDocumentCard[];
  items?: PlanDocumentCard[];
  counts?: { documents?: number; params?: number };
};

export type PlanSectionsData = {
  sections?: PlanSectionCard[];
  items?: PlanSectionCard[];
};

export type PlanSearchData = {
  hits?: PlanHitCard[];
  items?: PlanHitCard[];
};

export type PlanCrossCheckData = {
  findings?: PlanFindingCard[];
  items?: PlanFindingCard[];
  summary_counts?: PlanCheckCounts;
};

export function listPlans(projectId: string): Promise<PlanToolEnvelope<PlanListData>> {
  return api<PlanToolEnvelope<PlanListData>>(
    `/api/v1/projects/${encodeSeg(projectId)}/plans`,
  );
}

export function listPlanSections(
  projectId: string,
  entryId: string,
): Promise<PlanToolEnvelope<PlanSectionsData>> {
  return api<PlanToolEnvelope<PlanSectionsData>>(
    `/api/v1/projects/${encodeSeg(projectId)}/plans/${encodeSeg(entryId)}/sections`,
  );
}

export function searchPlans(
  projectId: string,
  body: { text?: string; member_id?: string; param_type?: string; inbox_entry_id?: string; limit?: number },
): Promise<PlanToolEnvelope<PlanSearchData>> {
  return api<PlanToolEnvelope<PlanSearchData>>(
    `/api/v1/projects/${encodeSeg(projectId)}/plans/search`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

export function crossCheckPlans(
  projectId: string,
  body: { inbox_entry_id?: string; member_id?: string; param_types?: string[] } = {},
): Promise<PlanToolEnvelope<PlanCrossCheckData>> {
  return api<PlanToolEnvelope<PlanCrossCheckData>>(
    `/api/v1/projects/${encodeSeg(projectId)}/plans/cross_check`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

export type PlanAnnotationItem = {
  stored_name: string;
  title: string;
  size_bytes: number;
  comment_count: number;
  modified_at: string;
  download_url: string;
};

export type PlanAnnotationsListResult = {
  project_id: string;
  items: PlanAnnotationItem[];
  count: number;
};

export type PlanPreviewSegment = {
  text: string;
  bold: boolean;
  comment_ids: string[];
};

export type PlanPreviewTableCell = {
  col_span: number;
  row_span: number;
  paragraphs: { segments: PlanPreviewSegment[] }[];
  images: { media_name: string; url: string; comment_ids: string[] }[];
  comment_ids: string[];
};

export type PlanPreviewBlock =
  | {
      kind: "heading";
      id: string;
      level: number;
      text: string;
      segments: PlanPreviewSegment[];
      comment_ids: string[];
    }
  | {
      kind: "paragraph";
      id: string;
      segments: PlanPreviewSegment[];
      comment_ids: string[];
    }
  | {
      kind: "image";
      id: string;
      media_name: string;
      url: string;
      comment_ids: string[];
    }
  | {
      kind: "table";
      id: string;
      rows: PlanPreviewTableCell[][];
      comment_ids: string[];
    };

export type PlanPreviewTocItem = {
  block_id: string;
  level: number;
  text: string;
};

export type PlanPreviewComment = {
  id: string;
  author: string;
  date: string;
  severity: "critical" | "high" | "medium" | "low" | null;
  category: string | null;
  text: string;
  sheet_refs: string[];
  block_id: string | null;
};

export type PlanPreviewDocument = {
  source: "inbox" | "annotation" | string;
  title: string;
  filename: string;
  download_url: string | null;
  toc: PlanPreviewTocItem[];
  blocks: PlanPreviewBlock[];
  comments: PlanPreviewComment[];
  counts: {
    blocks: number;
    toc: number;
    comments: number;
    images: number;
    tables: number;
  };
};

export type PlanPreviewTarget =
  | { source: "inbox"; id: string; label: string }
  | { source: "annotation"; name: string; label: string };

export function listPlanAnnotations(projectId: string): Promise<PlanAnnotationsListResult> {
  return api<PlanAnnotationsListResult>(
    `/api/v1/projects/${encodeSeg(projectId)}/plan-annotations`,
  );
}

export function deletePlanAnnotation(
  projectId: string,
  storedName: string,
): Promise<{ project_id: string; stored_name: string; deleted: boolean }> {
  return api<{ project_id: string; stored_name: string; deleted: boolean }>(
    `/api/v1/projects/${encodeSeg(projectId)}/plan-annotations/${encodeSeg(storedName)}`,
    { method: "DELETE" },
  );
}

export function getPlanPreview(
  projectId: string,
  target: PlanPreviewTarget,
): Promise<PlanPreviewDocument> {
  const qs =
    target.source === "annotation"
      ? query({ source: "annotation", name: target.name })
      : query({ source: "inbox", id: target.id });
  return api<PlanPreviewDocument>(
    `/api/v1/projects/${encodeSeg(projectId)}/plans/preview${qs}`,
  );
}

export function bridgeAbsoluteUrl(pathOrUrl: string): string {
  if (pathOrUrl.startsWith("http://127.0.0.1") || pathOrUrl.startsWith("http://localhost")) {
    assertLoopback(pathOrUrl);
    return pathOrUrl;
  }
  const origin = getBridgeOrigin();
  assertLoopback(origin);
  return `${origin}${pathOrUrl.startsWith("/") ? pathOrUrl : `/${pathOrUrl}`}`;
}
