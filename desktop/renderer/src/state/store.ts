import { useSyncExternalStore } from "react";
import {
  BridgeError,
  cancelSession,
  createSession,
  getHealth,
  getHitIndex,
  listProviders,
  getInbox,
  getReadiness3d,
  getSessionEvents,
  listProjects,
  listRegions,
  listSessions,
  listSheets,
  listPlans,
  listPlanAnnotations,
  deletePlanAnnotation,
  listPlanSections,
  listProjectDocuments,
  listReviewFindings,
  getPlanPreview,
  searchPlans,
  crossCheckPlans,
  mediaUrl,
  sceneMediaUrl,
  openUiEvents,
  postMessage,
  postUiAck,
  postUiState,
  renderSheet,
  uploadPlanDocument,
  type ChatItem,
  type DshSessionEvent,
  type DisplayCommand,
  type HealthProviders,
  type HealthResult,
  type InboxEntry,
  type InteractionMode,
  type InteractionTool,
  type PlanAnnotationItem,
  type PlanCheckCounts,
  type PlanDocumentCard,
  type PlanFindingCard,
  type PlanFindingStatus,
  type PlanHitCard,
  type PlanPreviewBlock,
  type PlanPreviewComment,
  type PlanPreviewDocument,
  type PlanPreviewTarget,
  type PlanSectionCard,
  type ProviderCatalogItem,
  type ProjectSummary,
  type Readiness3D,
  type RegionSummary,
  type RenderKind,
  type RenderResult,
  type SessionProvider,
  type SessionStatus,
  type SessionSummary,
  type SheetSummary,
  type ProjectDocumentsResult,
  type ProjectPlanDocument,
  type UiActiveObject,
  type UiFindingOverlayPointer,
  type UiLastCommand,
  type UiSelectionRegion,
  type UiStateSnapshot,
  type UiViewport,
  type WorldBox,
} from "../api/bridge";
import {
  clientToWorld,
  clientToWorldClamped,
  clampWorldBox,
  verifyCoordContract,
  type DisplayRotation,
  type FocusFrame,
  type WrapRect,
} from "../display/coords";
import {
  applyRevealMode,
  boxInsideView,
  focusFrameForBoxes,
  formalSheetNumber,
  groupFindingsByDrawing,
  marksInView,
  mergeMarks,
  normalizeRevealCommand,
  normalizeStoredFindings,
  normalizeWorldBox,
  revealFocusFrames,
  sheetHeading,
  sheetNumbersOf,
  shownFindingIds,
  unionWorldBox,
  type FindingGroup,
  type FindingMark,
  type RevealedEntry,
} from "../display/findingMarks";
import { canonicalCapabilityId } from "../chat-dsh/envelopeView";
import { sheetNumbersFromEvents } from "../chat-dsh/project";
import { hitIndexAlignedWithRender, isHitIndexReady, pickPadWorldForZoom, queryPoint, type HitEntity, type HitIndexDocument } from "../display/hitQuery";
import { activeObjectFromHit, withPickContext } from "../display/pickPayload";
import {
  chooseSourceDrawing,
  matchSourceEntities,
  sourceJumpHint,
  type SceneSourcePayload,
  type SourceJumpOutcome,
} from "../display/sceneSourceMessage";
import { createReportRetry, describeUiStateError, isUiStateSchemaRejection } from "./reportRetry";
import { createSessionPoll } from "./sessionPoll";
import { conversationEffect, type ConversationAction } from "./sessionPolicy";
import {
  bootstrapSheetView,
  canClosePane,
  canSplitPanes,
  createPaneId,
  defaultSheetView,
  MAX_DISPLAY_PANES,
  lowestPaneId,
  PRIMARY_PANE_ID,
  restoredSessionView,
  sessionRegionId,
  type DisplayLayoutPreset,
} from "./viewState";
import { cacheBustIfSame, createGenerationCounter, createSerialQueue, viewMatches } from "./viewLoad";
import {
  applySettingsToDocument,
  DEFAULT_SETTINGS,
  loadSettings,
  pickPreferredProvider,
  PREFERRED_PROVIDER,
  saveSettings,
  SETTINGS_VERSION,
  type CdmSettings,
  type FontFamilyId,
  type FontSizeBase,
  type ReasoningEffortSetting,
} from "../settings/storage";

export { pickPreferredProvider, PREFERRED_PROVIDER };

export type DisplayPane = {
  id: string;
  drawingId: string;
  regions: RegionSummary[];
  regionId: string | null;
  renderKind: RenderKind;
  render: RenderResult | null;
  pngSrc: string | null;
  rendering: boolean;
  viewport: UiViewport;
  displayRotation: DisplayRotation;
  viewFitSeq: number;
  hitIndex: HitIndexDocument | null;
  hitIndexStatus: "ready" | "unavailable" | "pending" | null;
  hitHint: string | null;
  activeObject: UiActiveObject | null;
  selectionRegion: UiSelectionRegion | null;
  boxDraft: BoxDraft | null;
  findingHighlights: HitEntity[];
  viewFocus: ViewFocusRequest | null;
  loadError: string | null;
};

const PANE_FIELD_KEYS = [
  "drawingId",
  "regions",
  "regionId",
  "renderKind",
  "render",
  "pngSrc",
  "rendering",
  "viewport",
  "displayRotation",
  "viewFitSeq",
  "hitIndex",
  "hitIndexStatus",
  "hitHint",
  "activeObject",
  "selectionRegion",
  "boxDraft",
  "findingHighlights",
  "viewFocus",
] as const;

type PaneFieldKey = (typeof PANE_FIELD_KEYS)[number];

function emptyDisplayPane(id: string): DisplayPane {
  return {
    id,
    drawingId: "",
    regions: [],
    regionId: null,
    renderKind: "sheet",
    render: null,
    pngSrc: null,
    rendering: false,
    viewport: { zoom: 1, pan_x: 0, pan_y: 0 },
    displayRotation: 0,
    viewFitSeq: 0,
    hitIndex: null,
    hitIndexStatus: null,
    hitHint: null,
    activeObject: null,
    selectionRegion: null,
    boxDraft: null,
    findingHighlights: [],
    viewFocus: null,
    loadError: null,
  };
}

function pickPaneFields(partial: Partial<AppState> | Partial<DisplayPane>): Partial<Omit<DisplayPane, "id">> {
  const next: Partial<Omit<DisplayPane, "id">> = {};
  for (const key of PANE_FIELD_KEYS) {
    if (key in partial && partial[key] !== undefined) {
      (next as Record<string, unknown>)[key] = partial[key];
    }
  }
  return next;
}

function mirrorsFromPane(pane: DisplayPane): Pick<AppState, PaneFieldKey> {
  return {
    drawingId: pane.drawingId,
    regions: pane.regions,
    regionId: pane.regionId,
    renderKind: pane.renderKind,
    render: pane.render,
    pngSrc: pane.pngSrc,
    rendering: pane.rendering,
    viewport: pane.viewport,
    displayRotation: pane.displayRotation,
    viewFitSeq: pane.viewFitSeq,
    hitIndex: pane.hitIndex,
    hitIndexStatus: pane.hitIndexStatus,
    hitHint: pane.hitHint,
    activeObject: pane.activeObject,
    selectionRegion: pane.selectionRegion,
    boxDraft: pane.boxDraft,
    findingHighlights: pane.findingHighlights,
    viewFocus: pane.viewFocus,
  };
}

export type DisplayTab = "2d" | "3d";
export type DrawerPane = "files" | "plan";
/** One-shot "fit one of these frames" (best first); Canvas2D picks and applies it once its image is laid out. */
export type ViewFocusRequest = { seq: number; drawingId: string; frames: FocusFrame[] };
export type StoredFindingsEntry = {
  status: "loading" | "ready" | "error" | "unavailable";
  items: FindingMark[];
  error: string | null;
};
export type ActiveFinding = { drawingId: string; findingId: string; paneId: string };
export type FindingIndexState = {
  status: "idle" | "loading" | "ready" | "error" | "unavailable";
  groups: FindingGroup[];
  unplaced: FindingMark[];
  total: number;
  error: string | null;
};
export type PlanUploadState = {
  status: "idle" | "uploading" | "processing" | "ingested" | "failed" | "timeout";
  name: string | null;
  entryId: string | null;
  message: string | null;
};
export type DrawerId = "left" | "right";
export type PlanCheckEmptyReason = "idle" | "no_doc" | "no_issues" | "insufficient";
export type PlanPreviewFocusRequest = {
  seq: number;
  commentId?: string | null;
  blockId?: string | null;
  quote?: string | null;
};

export type PlanPreviewOpenOptions = {
  focusCommentId?: string | null;
  focusFirstComment?: boolean;
  focusQuote?: string | null;
  focusSection?: string | null;
  focusTitle?: string | null;
  focusReason?: string | null;
};
export type { InteractionMode, InteractionTool };
export type BoxDraft = { first: { x: number; y: number } };
export type SkillPresetId = "structure_axis" | "architecture_opening" | "qa_cite" | "display_pilot";
export type ThemeName = "dark" | "light";

export const MIN_ZOOM = 0.05;
export const MAX_ZOOM = 20;
const VIEWPORT_REPORT_MS = 250;
const SSE_BACKOFF_MIN_MS = 500;
const SSE_BACKOFF_MAX_MS = 15_000;
const CLIENT_ID_KEY = "cdm-ui-client-id";
const LAST_CATALOG_KEY = "cdm-desktop-last-catalog";

type LastCatalog = { projectId: string; drawingId: string; regionId: string | null };

function readLastCatalog(): LastCatalog | null {
  try {
    const raw = localStorage.getItem(LAST_CATALOG_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<LastCatalog>;
    if (typeof parsed.projectId !== "string" || !parsed.projectId) return null;
    return {
      projectId: parsed.projectId,
      drawingId: typeof parsed.drawingId === "string" ? parsed.drawingId : "",
      regionId: typeof parsed.regionId === "string" && parsed.regionId ? parsed.regionId : null,
    };
  } catch {
    return null;
  }
}

function writeLastCatalog(): void {
  if (!state.projectId) return;
  try {
    localStorage.setItem(
      LAST_CATALOG_KEY,
      JSON.stringify({
        projectId: state.projectId,
        drawingId: state.drawingId,
        regionId: state.regionId,
      }),
    );
  } catch {
    /* quota / private mode */
  }
}

export const SKILL_PRESETS: Record<
  SkillPresetId,
  { label: string; skill_ids: string[]; allowed_object_types: string[] }
> = {
  structure_axis: {
    label: "结构轴网",
    skill_ids: [
      "constitution.grounded",
      "discipline.structure",
      "drawing.structure_plan",
      "task.axis_analysis",
    ],
    allowed_object_types: ["axis"],
  },
  architecture_opening: {
    label: "建筑洞口",
    skill_ids: ["constitution.grounded", "discipline.architecture", "task.architecture_opening"],
    allowed_object_types: ["Opening", "Door", "Window"],
  },
  qa_cite: {
    label: "仅引用问答",
    skill_ids: ["constitution.grounded", "task.qa_cite_only"],
    allowed_object_types: ["axis"],
  },
  display_pilot: {
    label: "展示调度",
    skill_ids: ["constitution.grounded", "task.display_pilot"],
    allowed_object_types: ["axis"],
  },
};

export type AppState = {
  theme: ThemeName;
  splashDone: boolean;
  tab: DisplayTab;
  projects: ProjectSummary[];
  projectId: string;
  sheets: SheetSummary[];
  inbox: InboxEntry[];
  inboxLoading: boolean;
  inboxError: string | null;
  drawingId: string;
  regions: RegionSummary[];
  regionId: string | null;
  renderKind: RenderKind;
  render: RenderResult | null;
  pngSrc: string | null;
  rendering: boolean;
  readiness: Readiness3D | null;
  sceneScope: string | null;
  sceneArtifactRef: string | null;
  sceneUrl: string | null;
  /**
   * What the last jump from a 3D component to its source drawing could not
   * show. `drawingId` is the sheet it opened; null when no sheet was opened.
   */
  sceneSourceNote: { text: string; drawingId: string | null } | null;
  /** True only while the third mode (整栋主体模型) owns the 3D view. */
  buildingMode: boolean;
  /** Last 2D/3D view used by each interaction mode, restored on mode switch. */
  modeViews: Record<InteractionMode, DisplayTab>;
  /** building_object_id the 3D viewer should focus (re-applied after reload). */
  sceneFocus: string | null;
  /** 3D marquee selection armed via the Model3D toolbar. */
  sceneBoxSelect: boolean;
  sessionId: string | null;
  sessionStatus: SessionStatus;
  provider: SessionProvider;
  /** Thinking effort the agent host reported when it last applied `provider`. */
  reasoningEffort: { provider: SessionProvider; effort: string } | null;
  /** User-selected thinking tier fallback and per-model overrides (off / low / high / max ...). */
  preferredReasoningEffort: ReasoningEffortSetting;
  reasoningEffortByProvider: Record<string, ReasoningEffortSetting>;
  /** Latest available providers returned by /api/v1/providers (including reasoning_efforts). */
  providerCatalog: ProviderCatalogItem[];
  defaultProvider: SessionProvider;
  timeoutSeconds: number;
  fontFamily: FontFamilyId;
  fontSizeBase: FontSizeBase;
  settingsOpen: boolean;
  leftDrawerOpen: boolean;
  rightDrawerOpen: boolean;
  drawerFocus: DrawerId | null;
  health: HealthResult | null;
  providers: HealthProviders | null;
  sessions: SessionSummary[];
  sessionsLoading: boolean;
  sessionsError: string | null;
  skillPreset: SkillPresetId;
  chatItems: ChatItem[];
  dshEvents: DshSessionEvent[];
  composer: string;
  sending: boolean;
  loadError: string | null;
  /** Send / cancel / open / new-chat failures; kept apart from loadError, which every sheet switch clears. */
  chatError: string | null;
  clientId: string;
  viewport: UiViewport;
  lastCommand: UiLastCommand | null;
  interactionMode: InteractionMode;
  interactionTool: InteractionTool;
  activeObject: UiActiveObject | null;
  selectionRegion: UiSelectionRegion | null;
  boxDraft: BoxDraft | null;
  hitIndex: HitIndexDocument | null;
  hitIndexStatus: "ready" | "unavailable" | "pending" | null;
  hitHint: string | null;
  displayRotation: DisplayRotation;
  viewFitSeq: number;
  drawerPane: DrawerPane;
  planDocs: PlanDocumentCard[];
  planSections: PlanSectionCard[];
  planFindings: PlanFindingCard[];
  planMentions: PlanHitCard[];
  planActiveEntryId: string | null;
  planActiveFindingId: string | null;
  planActiveSectionPath: string | null;
  planFocusQuote: string | null;
  planSummary: string | null;
  planFindingCounts: Partial<Record<string, number>> | null;
  planLoading: boolean;
  planError: string | null;
  planCheckOpen: boolean;
  planCheckFilename: string | null;
  planCheckEntryId: string | null;
  planCheckFindings: PlanFindingCard[];
  planCheckCounts: PlanCheckCounts | null;
  planCheckEmptyReason: PlanCheckEmptyReason;
  planAnnotations: PlanAnnotationItem[];
  planAnnotationsLoading: boolean;
  planAnnotationsError: string | null;
  planPreviewTarget: PlanPreviewTarget | null;
  planPreviewDoc: PlanPreviewDocument | null;
  planPreviewLoading: boolean;
  planPreviewError: string | null;
  planPreviewActiveCommentId: string | null;
  planPreviewCollapsed: boolean;
  planPreviewFocusRequest: PlanPreviewFocusRequest | null;
  findingHighlights: HitEntity[];
  viewFocus: ViewFocusRequest | null;
  /** App-wide 问题标注 switch; marks themselves live per drawing below. */
  findingOverlayVisible: boolean;
  /** reveal_findings payloads by drawing_id. */
  revealedFindings: Record<string, RevealedEntry>;
  /** GET review/findings?drawing_id= results by drawing_id. */
  storedFindings: Record<string, StoredFindingsEntry>;
  findingIndex: FindingIndexState;
  /** Formal sheet numbers ("06/33") by drawing_id, as findings, reveals and review tool results name them. */
  sheetNumbers: Record<string, string>;
  activeFinding: ActiveFinding | null;
  planUpload: PlanUploadState;
  panes: DisplayPane[];
  activePaneId: string;
};

const EMPTY_FINDING_INDEX: FindingIndexState = { status: "idle", groups: [], unplaced: [], total: 0, error: null };
const IDLE_PLAN_UPLOAD: PlanUploadState = { status: "idle", name: null, entryId: null, message: null };

function readClientId(): string {
  try {
    const existing = sessionStorage.getItem(CLIENT_ID_KEY);
    if (existing && existing.length >= 1 && existing.length <= 64) return existing;
    const id = crypto.randomUUID();
    sessionStorage.setItem(CLIENT_ID_KEY, id);
    return id;
  } catch {
    return crypto.randomUUID();
  }
}

function clampZoom(value: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, value));
}

const listeners = new Set<() => void>();

let state: AppState = {
  theme: "dark",
  splashDone: false,
  tab: "2d",
  projects: [],
  projectId: "",
  sheets: [],
  inbox: [],
  inboxLoading: false,
  inboxError: null,
  drawingId: "",
  regions: [],
  regionId: null,
  renderKind: "sheet",
  render: null,
  pngSrc: null,
  rendering: false,
  readiness: null,
  sceneScope: null,
  sceneArtifactRef: null,
  sceneUrl: null,
  sceneSourceNote: null,
  buildingMode: false,
  modeViews: { shower: "2d", interactor: "2d" },
  sceneFocus: null,
  sceneBoxSelect: false,
  sessionId: null,
  sessionStatus: "idle",
  provider: DEFAULT_SETTINGS.defaultProvider,
  reasoningEffort: null,
  preferredReasoningEffort: DEFAULT_SETTINGS.reasoningEffort,
  reasoningEffortByProvider: {},
  providerCatalog: [],
  defaultProvider: DEFAULT_SETTINGS.defaultProvider,
  timeoutSeconds: DEFAULT_SETTINGS.timeoutSeconds,
  fontFamily: "system",
  fontSizeBase: 13,
  settingsOpen: false,
  leftDrawerOpen: false,
  rightDrawerOpen: true,
  drawerFocus: null,
  health: null,
  providers: null,
  sessions: [],
  sessionsLoading: false,
  sessionsError: null,
  skillPreset: "structure_axis",
  chatItems: [],
  dshEvents: [],
  composer: "",
  sending: false,
  loadError: null,
  chatError: null,
  clientId: readClientId(),
  viewport: { zoom: 1, pan_x: 0, pan_y: 0 },
  lastCommand: null,
  interactionMode: "shower",
  interactionTool: "pick",
  activeObject: null,
  selectionRegion: null,
  boxDraft: null,
  hitIndex: null,
  hitIndexStatus: null,
  hitHint: null,
  displayRotation: 0,
  viewFitSeq: 0,
  drawerPane: "files",
  planDocs: [],
  planSections: [],
  planFindings: [],
  planMentions: [],
  planActiveEntryId: null,
  planActiveFindingId: null,
  planActiveSectionPath: null,
  planFocusQuote: null,
  planSummary: null,
  planFindingCounts: null,
  planLoading: false,
  planError: null,
  planCheckOpen: false,
  planCheckFilename: null,
  planCheckEntryId: null,
  planCheckFindings: [],
  planCheckCounts: null,
  planCheckEmptyReason: "idle",
  planAnnotations: [],
  planAnnotationsLoading: false,
  planAnnotationsError: null,
  planPreviewTarget: null,
  planPreviewDoc: null,
  planPreviewLoading: false,
  planPreviewError: null,
  planPreviewActiveCommentId: null,
  planPreviewCollapsed: false,
  planPreviewFocusRequest: null,
  findingHighlights: [],
  viewFocus: null,
  findingOverlayVisible: false,
  revealedFindings: {},
  storedFindings: {},
  findingIndex: EMPTY_FINDING_INDEX,
  sheetNumbers: {},
  activeFinding: null,
  planUpload: IDLE_PLAN_UPLOAD,
  panes: [emptyDisplayPane(PRIMARY_PANE_ID)],
  activePaneId: PRIMARY_PANE_ID,
};

const sessionPoll = createSessionPoll({
  clearTimeout: (id) => window.clearTimeout(id),
  setTimeout: (fn, ms) => window.setTimeout(fn, ms),
});
const paneGenerations = new Map<string, ReturnType<typeof createGenerationCounter>>();

function paneGeneration(paneId: string): ReturnType<typeof createGenerationCounter> {
  let counter = paneGenerations.get(paneId);
  if (!counter) {
    counter = createGenerationCounter();
    paneGenerations.set(paneId, counter);
  }
  return counter;
}

function resolvePaneId(paneId?: string): string {
  return paneId && state.panes.some((pane) => pane.id === paneId) ? paneId : state.activePaneId;
}

function getPane(paneId?: string): DisplayPane {
  const id = resolvePaneId(paneId);
  return state.panes.find((pane) => pane.id === id) ?? state.panes[0] ?? emptyDisplayPane(PRIMARY_PANE_ID);
}
const enqueueDisplayCommand = createSerialQueue();
const HIT_PIXEL_MISMATCH_HINT = "点选索引与图面尺寸不一致";
let uiEvents: EventSource | null = null;
let uiEventsProjectId: string | null = null;
let sseBackoffMs = SSE_BACKOFF_MIN_MS;
let sseReconnectTimer: number | null = null;
let viewportReportTimer: number | null = null;
let reportInFlight = false;
let reportQueued = false;
const reportRetry = createReportRetry();
/** False after a pre-1.3.0 bridge rejected finding_overlay; re-armed on SSE open. */
let uiStateFindingOverlay = true;
let viewFocusSeq = 0;
let storedFindingsSeq = 0;
const storedFindingsTokens = new Map<string, number>();
let findingIndexSeq = 0;
let planUploadSeq = 0;
let documentsRouteMissing = false;
let uiLifecycleBound = false;
let uiChannelReady = false;
let shuttingDown = false;
let bootPromise: Promise<void> | null = null;

// Client-side caches for instant (<16ms) switching between annotated / prefetched sheets
const HIT_INDEX_CACHE_MAX = 16;
const DECODED_IMAGE_CACHE_MAX = 8;
const regionsCache = new Map<string, RegionSummary[]>();
const renderCache = new Map<string, RenderResult>();
const hitIndexCache = new Map<string, HitIndexDocument>();
type DecodedSheetEntry = {
  blobUrl: string;
  bitmap: ImageBitmap | null;
  width: number;
  height: number;
};
const decodedSheetCache = new Map<string, DecodedSheetEntry>();
const decodeInFlight = new Map<string, Promise<DecodedSheetEntry | null>>();
const decodedSheetListeners = new Map<string, Set<() => void>>();
const prefetchInFlight = new Set<string>();

function sheetCacheKey(
  projectId: string,
  drawingId: string,
  kind: RenderKind,
  regionId: string | null,
  dpi: number,
): string {
  return `${projectId}|${drawingId}|${kind}|${kind === "working_set" ? (regionId ?? "") : ""}|${dpi}`;
}

function rememberHitIndex(key: string, doc: HitIndexDocument): void {
  if (hitIndexCache.has(key)) hitIndexCache.delete(key);
  hitIndexCache.set(key, doc);
  while (hitIndexCache.size > HIT_INDEX_CACHE_MAX) {
    const oldest = hitIndexCache.keys().next().value;
    if (oldest !== undefined) hitIndexCache.delete(oldest);
    else break;
  }
}

function notifyDecodedSheetReady(absUrl: string): void {
  const subs = decodedSheetListeners.get(absUrl);
  if (!subs) return;
  for (const cb of [...subs]) cb();
}

export function subscribeDecodedSheet(pngUrl: string | null | undefined, cb: () => void): () => void {
  if (!pngUrl) return () => undefined;
  const abs = mediaUrl(pngUrl);
  let subs = decodedSheetListeners.get(abs);
  if (!subs) {
    subs = new Set();
    decodedSheetListeners.set(abs, subs);
  }
  subs.add(cb);
  return () => {
    const setRef = decodedSheetListeners.get(abs);
    if (!setRef) return;
    setRef.delete(cb);
    if (!setRef.size) decodedSheetListeners.delete(abs);
  };
}

function rememberDecodedSheet(absUrl: string, entry: DecodedSheetEntry): void {
  if (decodedSheetCache.has(absUrl)) decodedSheetCache.delete(absUrl);
  decodedSheetCache.set(absUrl, entry);
  while (decodedSheetCache.size > DECODED_IMAGE_CACHE_MAX) {
    let victimKey: string | undefined;
    for (const candidateKey of decodedSheetCache.keys()) {
      const candidate = decodedSheetCache.get(candidateKey);
      const stillShown = state.panes.some(
        (pane) =>
          (candidate && pane.pngSrc === candidate.blobUrl) ||
          (pane.render?.png_url && mediaUrl(pane.render.png_url) === candidateKey),
      );
      if (!stillShown) {
        victimKey = candidateKey;
        break;
      }
    }
    if (victimKey === undefined) break;
    const evicted = decodedSheetCache.get(victimKey);
    decodedSheetCache.delete(victimKey);
    if (evicted) {
      evicted.bitmap?.close();
      URL.revokeObjectURL(evicted.blobUrl);
    }
  }
}

function touchDecodedSheet(absUrl: string): DecodedSheetEntry | null {
  const hit = decodedSheetCache.get(absUrl);
  if (!hit) return null;
  decodedSheetCache.delete(absUrl);
  decodedSheetCache.set(absUrl, hit);
  return hit;
}

function cachedSheetSrc(pngUrl: string): string {
  const abs = mediaUrl(pngUrl);
  const hit = touchDecodedSheet(abs);
  return hit ? hit.blobUrl : abs;
}

export function getDecodedSheetBitmap(pngUrl: string | null | undefined): ImageBitmap | null {
  if (!pngUrl) return null;
  const hit = touchDecodedSheet(mediaUrl(pngUrl));
  return hit?.bitmap ?? null;
}

/**
 * Downloads the sheet PNG once into memory and decodes it off the main thread
 * into a persistent ImageBitmap (immune to Blink's 128MB ImageDecodeCache
 * eviction), so Canvas2D can blit any prefetched sheet onto its viewport canvas
 * in <2ms with zero re-decode or GPU layer allocation stall.
 */
export function ensureDecodedSheet(pngUrl: string): Promise<DecodedSheetEntry | null> {
  const abs = mediaUrl(pngUrl);
  const existing = touchDecodedSheet(abs);
  if (existing) return Promise.resolve(existing);
  const pending = decodeInFlight.get(abs);
  if (pending) return pending;
  if (typeof fetch !== "function" || typeof URL === "undefined") {
    return Promise.resolve(null);
  }
  const task = (async (): Promise<DecodedSheetEntry | null> => {
    try {
      const resp = await fetch(abs);
      if (!resp.ok) return null;
      const blob = await resp.blob();
      const blobUrl = URL.createObjectURL(blob);
      let bitmap: ImageBitmap | null = null;
      let width = 0;
      let height = 0;
      if (typeof createImageBitmap === "function") {
        try {
          bitmap = await createImageBitmap(blob);
          width = bitmap.width;
          height = bitmap.height;
        } catch {
          bitmap = null;
        }
      }
      const entry: DecodedSheetEntry = { blobUrl, bitmap, width, height };
      rememberDecodedSheet(abs, entry);
      notifyDecodedSheetReady(abs);
      return entry;
    } catch {
      return null;
    } finally {
      decodeInFlight.delete(abs);
    }
  })();
  decodeInFlight.set(abs, task);
  return task;
}

function safeSheetSrc(resolvedUrl: string, previous: string | null, token: number): string {
  // Never append query strings to blob: URLs — Chromium treats blob:...?r=N as 404.
  if (resolvedUrl.startsWith("blob:")) return resolvedUrl;
  return cacheBustIfSame(resolvedUrl, previous, token);
}

function emit(): void {
  for (const listener of listeners) listener();
}

function set(partial: Partial<AppState>): void {
  state = { ...state, ...partial };
  const panePatch = pickPaneFields(partial);
  if (Object.keys(panePatch).length && !partial.panes) {
    const activeId = state.activePaneId;
    state = {
      ...state,
      panes: state.panes.map((pane) => (pane.id === activeId ? { ...pane, ...panePatch } : pane)),
    };
  }
  emit();
}

export function setActivePane(paneId: string): void {
  if (state.activePaneId === paneId) return;
  const pane = state.panes.find((item) => item.id === paneId);
  if (!pane) return;
  set({
    activePaneId: paneId,
    ...mirrorsFromPane(pane),
    panes: state.panes,
  });
  writeLastCatalog();
  void reportUiState();
}

export function splitActivePane(): void {
  if (!canSplitPanes(state.panes.length)) return;
  const source = getPane();
  const id = createPaneId(state.panes.map((pane) => pane.id));
  const clone: DisplayPane = {
    ...source,
    id,
    viewFitSeq: 0,
    boxDraft: null,
    viewFocus: null,
  };
  const panes = [...state.panes, clone];
  set({
    panes,
    activePaneId: id,
    ...mirrorsFromPane(clone),
  });
}

export function closePane(paneId?: string): void {
  if (!canClosePane(state.panes.length)) return;
  const closingId = resolvePaneId(paneId);
  const remainingIds = state.panes.map((pane) => pane.id).filter((id) => id !== closingId);
  const nextId =
    closingId === state.activePaneId
      ? (lowestPaneId(remainingIds) ?? remainingIds[0])
      : state.activePaneId;
  paneGenerations.delete(closingId);
  const panes = state.panes.filter((pane) => pane.id !== closingId);
  const next = panes.find((pane) => pane.id === nextId) ?? panes[0];
  set({
    panes,
    activePaneId: next.id,
    ...mirrorsFromPane(next),
  });
  writeLastCatalog();
  void reportUiState();
}

export function closeActivePane(): void {
  closePane(state.activePaneId);
}

function clonePaneFrom(source: DisplayPane, id: string): DisplayPane {
  return {
    ...source,
    id,
    viewFitSeq: 0,
    boxDraft: null,
    viewFocus: null,
    loadError: source.drawingId ? source.loadError : null,
  };
}

export function setDisplayLayout(preset: DisplayLayoutPreset): void {
  const current = state.panes;
  const active = getPane();
  if (preset === 1) {
    if (current.length === 1) return;
    for (const pane of current) {
      if (pane.id !== active.id) paneGenerations.delete(pane.id);
    }
    set({
      panes: [{ ...active }],
      activePaneId: active.id,
      ...mirrorsFromPane(active),
    });
    writeLastCatalog();
    void reportUiState();
    return;
  }
  if (preset === 2) {
    if (current.length === 2) return;
    if (current.length < 2) {
      const id = createPaneId(current.map((pane) => pane.id));
      const clone = clonePaneFrom(active, id);
      set({
        panes: [...current, clone],
        activePaneId: active.id,
        ...mirrorsFromPane(active),
      });
      return;
    }
    const partner = current.find((pane) => pane.id !== active.id);
    const keepIds = new Set([active.id, partner?.id].filter(Boolean) as string[]);
    for (const pane of current) {
      if (!keepIds.has(pane.id)) paneGenerations.delete(pane.id);
    }
    const panes = current.filter((pane) => keepIds.has(pane.id));
    set({
      panes,
      activePaneId: active.id,
      ...mirrorsFromPane(active),
    });
    writeLastCatalog();
    void reportUiState();
    return;
  }
  if (current.length >= MAX_DISPLAY_PANES) return;
  const next = [...current];
  while (next.length < MAX_DISPLAY_PANES) {
    const id = createPaneId(next.map((pane) => pane.id));
    next.push(active.drawingId ? clonePaneFrom(active, id) : emptyDisplayPane(id));
  }
  set({
    panes: next,
    activePaneId: active.id,
    ...mirrorsFromPane(active),
  });
}

export function fillEmptySlot(): void {
  if (state.panes.length !== 3) return;
  setDisplayLayout(4);
}

export function paneCount(): number {
  return state.panes.length;
}

function applyPanePatch(paneId: string, partial: Partial<Omit<DisplayPane, "id">>): void {
  const targetId = resolvePaneId(paneId);
  const panes = state.panes.map((pane) => (pane.id === targetId ? { ...pane, ...partial } : pane));
  if (targetId === state.activePaneId) {
    set({ ...partial, panes } as Partial<AppState>);
    return;
  }
  set({ panes });
}

export { MAX_DISPLAY_PANES, canClosePane, canSplitPanes };

export function getState(): AppState {
  return state;
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useApp(): AppState {
  return useSyncExternalStore(subscribe, getState, getState);
}

export function finishSplash(): void {
  set({ splashDone: true });
}

export const EMPTY_PROVIDERS_HINT = "无可用模型，请在设置中配置 API Key";

export function applyAvailableProviders(items: ProviderCatalogItem[]): void {
  const available = items.filter((item) => item.available !== false);
  const current = getState();
  const next = pickPreferredProvider(available, current.provider, current.defaultProvider);
  const patch: Partial<AppState> = { providerCatalog: available };
  if (next && next !== current.provider) patch.provider = next;
  if (available.length && !available.some((item) => item.id === current.defaultProvider)) {
    patch.defaultProvider = next;
  }
  set(patch);
}

export function effectiveReasoningEffortFor(providerId: SessionProvider): string | undefined {
  const item = state.providerCatalog.find((entry) => entry.id === providerId);
  const supported = item?.reasoning_efforts;
  if (!supported || supported.length === 0) return undefined;
  const perModel = state.reasoningEffortByProvider[providerId];
  if (perModel && supported.includes(perModel)) return perModel;
  if (item?.default_reasoning_effort && supported.includes(item.default_reasoning_effort)) {
    return item.default_reasoning_effort;
  }
  if (supported.includes(state.preferredReasoningEffort)) return state.preferredReasoningEffort;
  return supported[0];
}

export function normalizeProvider(value: string | undefined | null): SessionProvider {
  const folded = String(value || "").trim().toLowerCase().replace(/_/g, "-");
  if (folded === "live") return "cursor-cli";
  if (/^[a-z][a-z0-9-]{1,31}$/.test(folded)) return folded;
  return "scripted";
}

function syncDshTheme(theme: ThemeName): void {
  document.body.toggleAttribute("data-ds-dark-theme", theme === "dark");
}

export function applyTheme(theme: ThemeName): void {
  updateSettings({ theme });
  syncDshTheme(theme);
}

export function setSettingsOpen(open: boolean): void {
  set({ settingsOpen: open });
}

export function toggleDrawer(id: DrawerId): void {
  if (id === "left") {
    const open = !state.leftDrawerOpen;
    set({
      leftDrawerOpen: open,
      drawerFocus: open ? "left" : state.rightDrawerOpen ? "right" : null,
      ...(!open
        ? {
            planPreviewTarget: null,
            planPreviewDoc: null,
            planPreviewLoading: false,
            planPreviewError: null,
            planPreviewActiveCommentId: null,
          }
        : {}),
    });
    return;
  }
  const open = !state.rightDrawerOpen;
  set({
    rightDrawerOpen: open,
    drawerFocus: open ? "right" : state.leftDrawerOpen ? "left" : null,
  });
}

export function focusDrawer(id: DrawerId): void {
  if (id === "left" && !state.leftDrawerOpen) return;
  if (id === "right" && !state.rightDrawerOpen) return;
  if (state.drawerFocus === id) return;
  set({ drawerFocus: id });
}

export function closeFocusedDrawer(): boolean {
  if (state.planPreviewTarget) {
    closePlanPreview();
    return true;
  }
  const focus =
    state.drawerFocus ??
    (state.rightDrawerOpen ? "right" : state.leftDrawerOpen ? "left" : null);
  if (focus === "left" && state.leftDrawerOpen) {
    set({
      leftDrawerOpen: false,
      drawerFocus: state.rightDrawerOpen ? "right" : null,
    });
    return true;
  }
  if (focus === "right" && state.rightDrawerOpen) {
    set({
      rightDrawerOpen: false,
      drawerFocus: state.leftDrawerOpen ? "left" : null,
    });
    return true;
  }
  return false;
}

export function setProvider(provider: SessionProvider): void {
  set({ provider: normalizeProvider(provider) });
}

export function setPreferredReasoningEffort(effort: ReasoningEffortSetting): void {
  updateSettings({ reasoningEffort: effort });
}

export function setModelReasoningEffort(
  providerId: SessionProvider,
  effort: ReasoningEffortSetting,
): void {
  const normalized = normalizeProvider(providerId);
  const nextMap = { ...state.reasoningEffortByProvider, [normalized]: effort };
  updateSettings({ reasoningEffort: effort, reasoningEffortByProvider: nextMap });
}

export function updateSettings(patch: Partial<CdmSettings>): void {
  const next: CdmSettings = { ...loadSettings(), ...patch, v: SETTINGS_VERSION };
  saveSettings(next);
  applySettingsToDocument(next);
  window.cdmDesktop?.setTheme(next.theme);
  syncDshTheme(next.theme);
  const current = getState();
  set({
    theme: next.theme,
    fontFamily: next.fontFamily,
    fontSizeBase: next.fontSizeBase,
    timeoutSeconds: next.timeoutSeconds,
    defaultProvider: next.defaultProvider,
    preferredReasoningEffort: next.reasoningEffort,
    reasoningEffortByProvider: next.reasoningEffortByProvider,
    ...(patch.defaultProvider && !current.sessionId ? { provider: next.defaultProvider } : {}),
  });
}

export function resetSettings(): void {
  saveSettings(DEFAULT_SETTINGS);
  applySettingsToDocument(DEFAULT_SETTINGS);
  window.cdmDesktop?.setTheme(DEFAULT_SETTINGS.theme);
  syncDshTheme(DEFAULT_SETTINGS.theme);
  const keepProvider = Boolean(getState().sessionId);
  set({
    theme: DEFAULT_SETTINGS.theme,
    fontFamily: DEFAULT_SETTINGS.fontFamily,
    fontSizeBase: DEFAULT_SETTINGS.fontSizeBase,
    timeoutSeconds: DEFAULT_SETTINGS.timeoutSeconds,
    defaultProvider: DEFAULT_SETTINGS.defaultProvider,
    preferredReasoningEffort: DEFAULT_SETTINGS.reasoningEffort,
    reasoningEffortByProvider: DEFAULT_SETTINGS.reasoningEffortByProvider,
    provider: keepProvider ? getState().provider : DEFAULT_SETTINGS.defaultProvider,
  });
}

export function setTab(tab: DisplayTab): void {
  if (state.tab === tab) return;
  set({ tab });
  void reportUiState();
}

export function setInteractionMode(mode: InteractionMode): void {
  // Shower/interactor each remember their own 2D/3D view. Coming back from
  // building mode restores the mode's last view; switching between the two
  // interaction modes keeps whatever view is on screen.
  const view: DisplayTab = state.buildingMode ? state.modeViews[mode] : state.tab;
  if (mode === "shower") {
    clearInteraction();
    set({ tab: view, interactionMode: "shower", buildingMode: false });
    if (view === "3d") ensureModeSceneLoaded();
    void reportUiState();
    return;
  }
  const hint =
    state.render?.source === "compiler_preview"
      ? "整页预览无对齐索引，请切工作集或等 presenter"
      : null;
  set({ tab: view, interactionMode: "interactor", buildingMode: false, hitHint: hint });
  if (view === "3d") ensureModeSceneLoaded();
  void reportUiState();
  void ensureHitIndex();
}

/** Programmatic 2D/3D tab for model-driven content (show_sheet / show_scene). Not chrome. */
export function setModeView(view: DisplayTab): void {
  const mode = state.interactionMode;
  const modeViews = { ...state.modeViews, [mode]: view };
  set({ tab: view, buildingMode: false, modeViews });
  if (view === "3d") ensureModeSceneLoaded();
  void reportUiState();
}

function ensureModeSceneLoaded(): void {
  if (state.sceneUrl) return;
  const projectId = state.projectId;
  if (!projectId || !state.readiness?.interactive) return;
  const artifactRef = `${RENDER3D_REF_PREFIX}published`;
  set({
    sceneScope: "project",
    sceneArtifactRef: artifactRef,
    sceneUrl: sceneMediaUrl(projectId, artifactRef, sceneScopeQuery("project")),
  });
}

export function showBuildingModel(): void {
  const projectId = state.projectId;
  if (
    state.sceneUrl &&
    (state.sceneScope === "building" || state.sceneScope === "project")
  ) {
    set({ tab: "3d", buildingMode: true });
    void reportUiState();
    return;
  }
  if (projectId && state.readiness?.interactive) {
    loadScenePackage(projectId, `${RENDER3D_REF_PREFIX}published`, "building", { building: true });
    void reportUiState();
    return;
  }
  set({
    tab: "3d",
    buildingMode: true,
    sceneScope: "building",
    sceneArtifactRef: null,
    sceneUrl: null,
  });
  void reportUiState();
}

export function setInteractionTool(tool: InteractionTool): void {
  set({ interactionTool: tool, boxDraft: null });
  void reportUiState();
}

export function clearInteraction(): void {
  set({
    activeObject: null,
    selectionRegion: null,
    boxDraft: null,
    interactionTool: "pick",
    hitHint: null,
    findingHighlights: [],
    panes: state.panes.map((pane) => ({
      ...pane,
      activeObject: null,
      selectionRegion: null,
      boxDraft: null,
      hitHint: null,
      findingHighlights: [],
    })),
  });
}

export function cancelBoxDraft(): boolean {
  const pane = getPane();
  if (!pane.boxDraft && !pane.selectionRegion) return false;
  applyPanePatch(pane.id, { boxDraft: null, selectionRegion: null });
  void reportUiState();
  return true;
}

export async function ensureHitIndex(token?: number, paneId?: string): Promise<void> {
  const targetId = resolvePaneId(paneId);
  const pane = getPane(targetId);
  const generation = paneGeneration(targetId);
  const resolvedToken = token ?? generation.value;
  const projectId = state.projectId;
  const drawingId = pane.drawingId;
  const renderKind = pane.renderKind;
  const regionId = pane.regionId;
  if (!projectId || !drawingId) {
    applyPanePatch(targetId, { hitIndex: null, hitIndexStatus: "unavailable" });
    return;
  }
  const hKey = sheetCacheKey(projectId, drawingId, renderKind, regionId, 96);
  const cached = hitIndexCache.get(hKey);
  if (cached) {
    const ready = isHitIndexReady(cached) && hitIndexAlignedWithRender(cached, pane.render);
    applyPanePatch(targetId, {
      hitIndex: cached,
      hitIndexStatus: ready ? "ready" : "unavailable",
    });
    return;
  }
  applyPanePatch(targetId, { hitIndexStatus: pane.hitIndexStatus ?? "pending" });
  try {
    const document = (await getHitIndex({
      projectId,
      drawingId,
      kind: renderKind,
      regionId: renderKind === "working_set" ? regionId : null,
      dpi: 96,
    })) as HitIndexDocument;
    rememberHitIndex(hKey, document);
    if (!generation.isCurrent(resolvedToken)) return;
    if (!viewMatches(getPane(targetId), { drawingId, kind: renderKind, regionId })) return;
    const ready = isHitIndexReady(document) && hitIndexAlignedWithRender(document, getPane(targetId).render);
    applyPanePatch(targetId, {
      hitIndex: document,
      hitIndexStatus: ready ? "ready" : "unavailable",
      hitHint:
        state.interactionMode === "interactor" && !ready && state.tab === "2d"
          ? isHitIndexReady(document)
            ? HIT_PIXEL_MISMATCH_HINT
            : "整页预览无对齐索引，请切工作集或等 presenter"
          : getPane(targetId).hitHint,
    });
  } catch {
    if (!generation.isCurrent(resolvedToken)) return;
    if (!viewMatches(getPane(targetId), { drawingId, kind: renderKind, regionId })) return;
    applyPanePatch(targetId, {
      hitIndex: null,
      hitIndexStatus: "unavailable",
      hitHint:
        state.interactionMode === "interactor" && state.tab === "2d"
          ? "整页预览无对齐索引，请切工作集或等 presenter"
          : getPane(targetId).hitHint,
    });
  }
}

function viewportForPick(override?: { zoom: number; pan_x: number; pan_y: number }, paneId?: string): UiViewport {
  return override ?? getPane(paneId).viewport;
}

export function pickAtClient(
  clientX: number,
  clientY: number,
  wrap: WrapRect,
  viewport?: { zoom: number; pan_x: number; pan_y: number },
  paneId?: string,
): void {
  if (state.tab !== "2d" || state.interactionMode !== "interactor") return;
  const targetId = resolvePaneId(paneId);
  if (targetId !== state.activePaneId) setActivePane(targetId);
  const pane = getPane(targetId);
  const index = pane.hitIndex;
  if (!index || !isHitIndexReady(index)) {
    applyPanePatch(targetId, {
      activeObject: null,
      selectionRegion: null,
      hitHint: "整页预览无对齐索引，请切工作集或等 presenter",
    });
    void reportUiState();
    return;
  }
  if (!hitIndexAlignedWithRender(index, pane.render)) {
    applyPanePatch(targetId, {
      activeObject: null,
      selectionRegion: null,
      hitHint: HIT_PIXEL_MISMATCH_HINT,
    });
    void reportUiState();
    return;
  }
  const pickViewport = viewportForPick(viewport, targetId);
  const world = clientToWorld(
    clientX,
    clientY,
    wrap,
    pickViewport,
    index.view_xyxy,
    index.pixel_size,
    pane.displayRotation,
  );
  if (!world) {
    applyPanePatch(targetId, { activeObject: null, selectionRegion: null });
    void reportUiState();
    return;
  }
  const hit = queryPoint(index, world.x, world.y, pickPadWorldForZoom(index, pickViewport.zoom));
  if (!hit) {
    applyPanePatch(targetId, { activeObject: null, selectionRegion: null });
    void reportUiState();
    return;
  }
  const active = activeObjectFromHit(hit, {
    drawing_id: pane.drawingId,
    region_id: pane.regionId,
    point: [world.x, world.y],
  });
  applyPanePatch(targetId, {
    activeObject: active,
    selectionRegion: null,
    boxDraft: null,
    hitHint: null,
    findingHighlights: [],
  });
  void reportUiState();
  void mentionPlanFromPick(active.label);
}

export type ScenePickPayload = {
  scene_object_id: string;
  solid_id?: string;
  building_object_ids?: string[];
};

export function applyScenePick(payload: ScenePickPayload): void {
  const sceneObjectId = String(payload.scene_object_id || "").trim();
  if (!sceneObjectId) return;
  const solidId = String(payload.solid_id || "").trim();
  const buildingIds = Array.from(
    new Set(
      (payload.building_object_ids || [])
        .map((item) => String(item || "").trim())
        .filter(Boolean),
    ),
  );
  // No point here: the viewer reports which solid was hit, not where, and a 3D
  // hit would be scene coordinates anyway — not the sheet world that grid
  // adoption measures against.
  const active: UiActiveObject = {
    object_id: sceneObjectId,
    object_namespace: "scene_object",
    drawing_id: state.drawingId || "",
    scene_object_id: sceneObjectId,
    kind: "solid",
    fact_ref: null,
    solid_id: solidId || null,
    building_object_ids: buildingIds,
  };
  set({ activeObject: active, selectionRegion: null, boxDraft: null, hitHint: null });
  void reportUiState();
}

/**
 * The viewer cleared its selection (empty marquee or a click on empty canvas).
 * Mirror it, or the pick chip and the ui/state snapshot keep advertising an
 * object the user already deselected.
 */
export function clearScenePick(): void {
  set({ activeObject: null, selectionRegion: null, boxDraft: null, hitHint: null });
  void reportUiState();
}

const RENDER3D_REF_PREFIX = "artifact:render3d:shower-3d@1.0.0:";

function sceneScopeQuery(sceneScope: string | null | undefined): string {
  const scope = String(sceneScope || "");
  const usp = new URLSearchParams();
  if (scope.startsWith("discipline:") && scope.includes("+storey:")) {
    const [disc, storey] = scope.split("+storey:", 2);
    usp.set("discipline", disc.slice("discipline:".length));
    usp.set("storey", storey);
  } else if (scope.startsWith("discipline:")) {
    usp.set("discipline", scope.slice("discipline:".length));
  } else if (scope.startsWith("storey:")) {
    usp.set("storey", scope.slice("storey:".length));
  } else if (scope === "building" || scope === "project") {
    usp.set("scope", "project");
  }
  const text = usp.toString();
  return text ? `?${text}` : "";
}

function loadScenePackage(
  projectId: string,
  artifactRef: string,
  sceneScope: string | null,
  options?: { building?: boolean },
): void {
  const url = sceneMediaUrl(projectId, artifactRef, sceneScopeQuery(sceneScope));
  const building = options?.building ?? state.buildingMode;
  // A model-driven scene load counts as the current mode's 3D view unless the
  // third (building) mode owns it; keep that mode's remembered view intact.
  const modeViews = building
    ? state.modeViews
    : { ...state.modeViews, [state.interactionMode]: "3d" as DisplayTab };
  set({
    sceneScope,
    sceneArtifactRef: artifactRef,
    sceneUrl: url,
    tab: "3d",
    buildingMode: building,
    modeViews,
  });
}

function worldFrame(paneId?: string): {
  view: [number, number, number, number];
  pixels: [number, number];
} | null {
  const pane = getPane(paneId);
  const index = pane.hitIndex;
  const render = pane.render;
  if (
    index &&
    isHitIndexReady(index) &&
    hitIndexAlignedWithRender(index, render) &&
    index.view_xyxy.length >= 4
  ) {
    return { view: index.view_xyxy, pixels: index.pixel_size };
  }
  if (
    render &&
    render.world_xyxy.length >= 4 &&
    render.pixel_size[0] > 0 &&
    render.pixel_size[1] > 0
  ) {
    return { view: render.world_xyxy, pixels: render.pixel_size };
  }
  return null;
}

export function boxClickAtClient(
  clientX: number,
  clientY: number,
  wrap: WrapRect,
  viewport?: { zoom: number; pan_x: number; pan_y: number },
  paneId?: string,
): void {
  if (state.tab !== "2d" || state.interactionMode !== "interactor") return;
  const targetId = resolvePaneId(paneId);
  if (targetId !== state.activePaneId) setActivePane(targetId);
  const pane = getPane(targetId);
  const frame = worldFrame(targetId);
  if (!frame) {
    applyPanePatch(targetId, { hitHint: "无法换算世界坐标" });
    return;
  }
  const world = clientToWorldClamped(
    clientX,
    clientY,
    wrap,
    viewportForPick(viewport, targetId),
    frame.view,
    frame.pixels,
    pane.displayRotation,
  );
  if (!world) return;
  if (!pane.boxDraft) {
    applyPanePatch(targetId, { boxDraft: { first: world }, activeObject: null });
    return;
  }
  const box = clampWorldBox(pane.boxDraft.first, world);
  const region: UiSelectionRegion = {
    xmin: box.xmin,
    ymin: box.ymin,
    xmax: box.xmax,
    ymax: box.ymax,
    frame: "world",
    drawing_id: pane.drawingId,
    region_id: pane.regionId,
    render_kind: pane.renderKind === "sheet" ? "sheet" : "working_set",
  };
  applyPanePatch(targetId, {
    selectionRegion: region,
    activeObject: null,
    boxDraft: null,
    hitHint: null,
  });
  void reportUiState();
}

export function setComposer(composer: string): void {
  set({ composer });
}

export function setSkillPreset(skillPreset: SkillPresetId): void {
  applyConversationPolicy({ kind: "skill_preset" });
  set({ skillPreset });
}

function applyConversationPolicy(action: ConversationAction): void {
  if (conversationEffect(action) === "reset") discardLiveSession();
}

function discardLiveSession(): void {
  stopPolling();
  abandonPendingSend();
  conversationProjectId = null;
  set({
    sessionId: null,
    sessionStatus: "idle",
    chatItems: [],
    dshEvents: [],
    sending: false,
    chatError: null,
  });
}

function stopPolling(): void {
  sessionPoll.stop();
}

function chatKey(item: ChatItem): string {
  if (item.kind === "tool_card") return `tool:${item.call_id}`;
  if (item.kind === "user") return `user:${item.turn_id}`;
  if (item.kind === "assistant") return `assistant:${item.turn_id}`;
  if (item.kind === "display_notice") return `display:${item.call_id}`;
  return `system:${item.turn_id ?? ""}:${item.text ?? ""}`;
}

function mergeChat(previous: ChatItem[], incoming: ChatItem[], reset: boolean): ChatItem[] {
  if (reset) return incoming;
  // chat_items 为追加式列表，同一 turn 可能有多条 assistant 项（工具调用前后各一条）。
  // 按「基础 key + 第 n 次出现」配对合并，避免 Map 直接覆盖导致丢消息。
  const map = new Map<string, ChatItem>();
  const put = (item: ChatItem, seen: Map<string, number>): void => {
    const base = chatKey(item);
    const ordinal = seen.get(base) ?? 0;
    seen.set(base, ordinal + 1);
    map.set(`${base}#${ordinal}`, item);
  };
  const seenPrevious = new Map<string, number>();
  for (const item of previous) put(item, seenPrevious);
  const seenIncoming = new Map<string, number>();
  for (const item of incoming) put(item, seenIncoming);
  return [...map.values()];
}

function dshEventKey(event: DshSessionEvent): string {
  if (typeof event.seq === "number") return `seq:${event.seq}`;
  return `anon:${event.type ?? ""}:${JSON.stringify(event.data ?? {})}`;
}

function mergeDshEvents(
  previous: DshSessionEvent[],
  incoming: DshSessionEvent[],
  reset: boolean,
): DshSessionEvent[] {
  if (reset) return incoming;
  if (!incoming.length) return previous;
  const map = new Map<string, DshSessionEvent>();
  for (const event of previous) map.set(dshEventKey(event), event);
  for (const event of incoming) map.set(dshEventKey(event), event);
  return [...map.values()].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
}

async function tickPoll(sessionId: string, generation: number): Promise<void> {
  if (!sessionPoll.canCommit(sessionId, generation, getState().sessionId)) return;
  sessionPoll.markInFlight(true);
  try {
    const reset = sessionPoll.afterSequence === 0;
    const result = await getSessionEvents(sessionId, sessionPoll.afterSequence);
    if (!sessionPoll.canCommit(sessionId, generation, getState().sessionId)) return;
    sessionPoll.afterSequence = result.head_sequence;
    const chatItems = mergeChat(getState().chatItems, result.chat_items, reset);
    const dshEvents = mergeDshEvents(getState().dshEvents, result.dsh_events ?? [], reset);
    set({
      chatItems,
      dshEvents,
      sessionStatus: result.status,
    });
    learnSheetNumbers(sheetNumbersFromEvents(result.dsh_events ?? []));
    const touchedAnnotation = (result.dsh_events ?? []).some((ev) => {
      const data = ev.data as Record<string, unknown> | undefined;
      const cap = canonicalCapabilityId(String(data?.name ?? data?.toolName ?? ""));
      return cap === "plan.annotate_review";
    });
    const touchedFindings = (result.dsh_events ?? []).some((ev) => {
      const data = ev.data as Record<string, unknown> | undefined;
      const cap = canonicalCapabilityId(String(data?.name ?? data?.toolName ?? ""));
      return cap === "review.findings.record" || cap === "ui.reveal_findings";
    });
    if (touchedAnnotation || result.status !== "running") {
      void loadPlanAnnotations();
    }
    if (touchedFindings) {
      if (!state.findingOverlayVisible) set({ findingOverlayVisible: true });
      void loadFindingIndex();
    }
    if (result.status === "running") {
      sessionPoll.schedule(sessionId, generation, () => void tickPoll(sessionId, generation), 60);
      return;
    }
    sessionPoll.release();
  } catch {
    if (!sessionPoll.canCommit(sessionId, generation, getState().sessionId)) return;
    sessionPoll.schedule(sessionId, generation, () => void tickPoll(sessionId, generation), 250);
  } finally {
    if (sessionPoll.generation === generation) sessionPoll.markInFlight(false);
  }
}

function startPolling(sessionId: string): void {
  const { started, generation } = sessionPoll.start(sessionId);
  if (!started) return;
  void tickPoll(sessionId, generation);
}

function findingOverlayPointer(): UiFindingOverlayPointer | null {
  const drawingId = state.drawingId;
  if (!drawingId || state.tab !== "2d") return null;
  const pane = getPane();
  const drawn = state.findingOverlayVisible && hitIndexAlignedWithRender(pane.hitIndex, pane.render);
  const active = state.activeFinding;
  return {
    drawing_id: drawingId,
    visible: state.findingOverlayVisible,
    shown_finding_ids: drawn ? shownFindingIds(marksInView(marksForDrawing(drawingId), worldFrame()?.view)) : [],
    active_finding_id:
      active && active.drawingId === drawingId && active.paneId === pane.id ? active.findingId : null,
    revealed_request_id: ownEntry(state.revealedFindings, drawingId)?.request_id ?? null,
  };
}

function buildUiSnapshot(connected: boolean): UiStateSnapshot {
  const sheet = state.sheets.find((item) => item.drawing_id === state.drawingId);
  const snapshot: UiStateSnapshot = {
    schema_version: uiStateFindingOverlay ? "1.3.0" : "1.2.0",
    client_id: state.clientId,
    session_ref: state.sessionId,
    project_id: state.projectId,
    connected,
    view_mode: state.tab,
    drawing_id: state.drawingId || null,
    region_id: state.regionId,
    render_kind: state.renderKind,
    sheet_title: sheet?.title ?? null,
    viewport: {
      zoom: clampZoom(state.viewport.zoom),
      pan_x: state.viewport.pan_x,
      pan_y: state.viewport.pan_y,
    },
    last_command: state.lastCommand,
    rotation: state.displayRotation,
    // Shower/interactor now own the 3D view too; "building" is only the
    // explicit third mode, no longer implied by tab === "3d".
    display_mode: state.tab === "3d" && state.buildingMode ? "building" : state.interactionMode,
    interaction_mode: state.interactionMode,
    interaction_tool: state.interactionTool,
    active_object: state.activeObject,
    selection_region: state.selectionRegion,
    updated_at: new Date().toISOString(),
    plan_check: state.planCheckOpen
      ? {
        plan_filename: state.planCheckFilename,
        inbox_entry_id: state.planCheckEntryId,
        finding_count: state.planCheckFindings.length,
        p0_count:
          state.planCheckCounts?.p0 ??
          state.planCheckFindings.filter((item) => item.severity === "P0").length,
        active_finding_id: state.planActiveFindingId,
      }
      : null,
  };
  if (state.readiness) {
    snapshot.readiness_3d = {
      ready: state.readiness.ready,
      interactive: state.readiness.interactive,
      reason_codes: state.readiness.reason_codes,
    };
  }
  if (uiStateFindingOverlay) snapshot.finding_overlay = findingOverlayPointer();
  return snapshot;
}

export async function reportUiState(options?: { connected?: boolean }): Promise<void> {
  if (!state.projectId || !uiChannelReady) return;
  if (options?.connected === false) {
    try {
      await postUiState(buildUiSnapshot(false), { keepalive: true });
    } catch {
      /* unload: ignore */
    }
    return;
  }
  // A fresh call always carries newer state than an armed retry would, so the
  // retry is superseded instead of raced.
  reportRetry.cancel();
  if (reportInFlight) {
    reportQueued = true;
    return;
  }
  reportInFlight = true;
  let downgraded = false;
  try {
    do {
      reportQueued = false;
      await postUiState(buildUiSnapshot(true));
    } while (reportQueued);
    reportRetry.reset();
  } catch (error) {
    if (uiStateFindingOverlay && isUiStateSchemaRejection(error)) {
      uiStateFindingOverlay = false;
      downgraded = true;
      console.warn(`ui/state 1.3.0 rejected, falling back to 1.2.0: ${describeUiStateError(error)}`);
    } else {
      // A silently dropped snapshot leaves the bridge advertising stale state
      // (e.g. "no object selected" chat turns after a bridge restart), so the
      // failure retries with backoff and the reason — including a 400's response
      // text — lands in client.jsonl via the errorReporter console hook. Still
      // must not surface as loadError.
      console.error(`ui/state report failed: ${describeUiStateError(error)}`);
      reportRetry.scheduleRetry(() => void reportUiState());
    }
  } finally {
    reportInFlight = false;
  }
  if (downgraded) void reportUiState();
}

function scheduleViewportReport(): void {
  if (!uiChannelReady) return;
  if (viewportReportTimer !== null) return;
  viewportReportTimer = window.setTimeout(() => {
    viewportReportTimer = null;
    void reportUiState();
  }, VIEWPORT_REPORT_MS);
}

export function setDisplayRotation(angle: DisplayRotation, paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  if (getPane(targetId).displayRotation === angle) return;
  applyPanePatch(targetId, { displayRotation: angle });
  void reportUiState();
}

export function cycleDisplayRotation(paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  setDisplayRotation(((getPane(targetId).displayRotation + 90) % 360) as DisplayRotation, targetId);
}

export function initDisplayRotationFromPixels(width: number, height: number, paneId?: string): void {
  setDisplayRotation(height > width ? 90 : 0, paneId);
}

export function requestViewFit(paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  applyPanePatch(targetId, { viewFitSeq: getPane(targetId).viewFitSeq + 1 });
}

export function requestViewFocus(
  frames: FocusFrame[],
  paneId?: string,
  drawingIdOverride?: string,
): void {
  const targetId = resolvePaneId(paneId);
  const drawingId = drawingIdOverride ?? getPane(targetId).drawingId;
  if (!drawingId || !frames.length) return;
  viewFocusSeq += 1;
  applyPanePatch(targetId, { viewFocus: { seq: viewFocusSeq, drawingId, frames } });
}

/** Canvas2D consumed the request; a later remount must not replay it. */
export function settleViewFocus(seq: number, paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  if (getPane(targetId).viewFocus?.seq !== seq) return;
  applyPanePatch(targetId, { viewFocus: null });
}

export const SCENE_CAMERA_EVENT = "cdm-shower3d-camera";

export type SceneCameraCommand =
  | { action: "reset" }
  | { action: "rotate"; azimuth_delta?: number; elevation_delta?: number }
  | { action: "zoom"; factor: number }
  | { action: "pan"; dx?: number; dy?: number }
  | { action: "focus"; building_object_id?: string; scene_object_id?: string }
  | { action: "select_box"; enabled: boolean }
  /** One storey (by id, elevation or the drawing that shows it); "all" for the whole building. */
  | { action: "storey"; storey?: string; drawing_id?: string; top?: boolean }
  /** The viewer's shows: the guided tour, the construction-order growth, a screenshot to save. */
  | { action: "tour" }
  | { action: "grow" }
  | { action: "screenshot"; width?: number };

export function dispatchSceneCamera(command: SceneCameraCommand): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(SCENE_CAMERA_EVENT, { detail: command }));
}

/**
 * Focus the loaded 3D scene on one building object (null restores the full
 * view). The id also persists in state so Model3DTab can re-apply it when the
 * viewer iframe (re)loads and fires its ready event.
 */
export function focusSceneObject(buildingObjectId: string | null): void {
  set({ sceneFocus: buildingObjectId });
  if (buildingObjectId) {
    dispatchSceneCamera({ action: "focus", building_object_id: buildingObjectId });
  } else {
    dispatchSceneCamera({ action: "focus" });
  }
}

export function clearSceneFocus(): void {
  set({ sceneFocus: null });
}

export function setSceneBoxSelect(enabled: boolean): void {
  set({ sceneBoxSelect: enabled });
  dispatchSceneCamera({ action: "select_box", enabled });
}

/** Interactor entry point: jump to the 3D view focused on the active object. */
export function viewActiveObjectIn3D(): void {
  const target = (state.activeObject?.building_object_ids || [])[0] || null;
  if (!target) return;
  const modeViews = { ...state.modeViews, [state.interactionMode]: "3d" as DisplayTab };
  set({ tab: "3d", buildingMode: false, modeViews });
  ensureModeSceneLoaded();
  focusSceneObject(target);
  void reportUiState();
}

export function setViewport(zoom: number, panX: number, panY: number, paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  const next: UiViewport = {
    zoom: clampZoom(zoom),
    pan_x: panX,
    pan_y: panY,
  };
  const prev = getPane(targetId).viewport;
  if (prev.zoom === next.zoom && prev.pan_x === next.pan_x && prev.pan_y === next.pan_y) return;
  const panes = state.panes.map((pane) => (pane.id === targetId ? { ...pane, viewport: next } : pane));
  state = {
    ...state,
    viewport: targetId === state.activePaneId ? next : state.viewport,
    panes,
  };
  scheduleViewportReport();
}

function bindUiLifecycle(): void {
  if (uiLifecycleBound) return;
  uiLifecycleBound = true;
  window.addEventListener("beforeunload", () => {
    shuttingDown = true;
    if (sseReconnectTimer !== null) window.clearTimeout(sseReconnectTimer);
    if (uiEvents) {
      uiEvents.close();
      uiEvents = null;
    }
    void reportUiState({ connected: false });
  });
}

function stopUiEvents(): void {
  if (sseReconnectTimer !== null) {
    window.clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  const source = uiEvents;
  uiEvents = null;
  uiEventsProjectId = null;
  if (source) source.close();
}

function scheduleSseReconnect(): void {
  if (shuttingDown || !uiChannelReady) return;
  if (sseReconnectTimer !== null) return;
  const delay = sseBackoffMs;
  sseBackoffMs = Math.min(sseBackoffMs * 2, SSE_BACKOFF_MAX_MS);
  sseReconnectTimer = window.setTimeout(() => {
    sseReconnectTimer = null;
    connectUiEvents();
  }, delay);
}

function connectUiEvents(): void {
  if (shuttingDown || !state.projectId) return;
  stopUiEvents();
  const projectId = state.projectId;
  const source = openUiEvents(projectId, state.clientId);
  uiEvents = source;
  uiEventsProjectId = projectId;
  source.addEventListener("display_command", (event: Event) => {
    const raw = (event as MessageEvent<string>).data;
    let command: DisplayCommand;
    try {
      command = parseDisplayCommand(raw);
    } catch {
      return;
    }
    void applyDisplayCommand(command);
  });
  source.onopen = () => {
    sseBackoffMs = SSE_BACKOFF_MIN_MS;
    // A reconnect may mean a restarted, newer bridge: offer 1.3.0 again.
    uiStateFindingOverlay = true;
    void reportUiState();
  };
  source.onerror = () => {
    if (uiEvents !== source) return;
    uiEvents = null;
    source.close();
    scheduleSseReconnect();
  };
}

function ensureUiEvents(): void {
  if (shuttingDown || !state.projectId) return;
  if (uiEvents && uiEventsProjectId === state.projectId && uiEvents.readyState !== EventSource.CLOSED) {
    return;
  }
  connectUiEvents();
}

function parseDisplayCommand(raw: string): DisplayCommand {
  const parsed = JSON.parse(raw) as DisplayCommand;
  if (!parsed || typeof parsed !== "object" || !parsed.request_id) {
    throw new DisplayCommandError("invalid_input");
  }
  return parsed;
}

class DisplayCommandError extends Error {
  readonly reason_code: string;

  constructor(reason_code: string) {
    super(reason_code);
    this.name = "DisplayCommandError";
    this.reason_code = reason_code;
  }
}

async function ackDisplayCommand(
  requestId: string,
  status: "applied" | "failed",
  reasonCode: string | null,
): Promise<void> {
  const lastCommand: UiLastCommand = {
    request_id: requestId,
    status,
    reason_code: reasonCode,
  };
  set({ lastCommand });
  try {
    await postUiAck({
      request_id: requestId,
      client_id: state.clientId,
      status,
      reason_code: reasonCode,
    });
  } catch {
    /* still report local last_command */
  }
  await reportUiState();
}

export async function applyDisplayCommand(command: DisplayCommand): Promise<void> {
  return enqueueDisplayCommand(() => applyDisplayCommandNow(command));
}

async function applyDisplayCommandNow(command: DisplayCommand): Promise<void> {
  const requestId = command.request_id;
  if (!requestId) {
    return;
  }
  let appliedReason: string | null = null;
  try {
    if (command.action === "show_plan_check") {
      await applyShowPlanCheck(command);
    } else if (command.action === "show_scene") {
      const projectId = command.project_id || state.projectId;
      const artifactRef = String(command.artifact_ref || "");
      if (!projectId || !artifactRef.startsWith(RENDER3D_REF_PREFIX)) {
        throw new DisplayCommandError("scope_shard_missing");
      }
      loadScenePackage(projectId, artifactRef, command.scene_scope ?? null);
      // Object semantics: an explicit focus param or an object: scope means
      // "aim the camera at this object once the scene is up". The ready event
      // in Model3DTab re-applies sceneFocus after the iframe (re)loads.
      const scope = String(command.scene_scope ?? "");
      const focusId = String(command.focus ?? "").trim()
        || (scope.startsWith("object:") ? scope.slice("object:".length) : "");
      if (focusId) focusSceneObject(focusId);
      else set({ sceneFocus: null });
    } else if (command.action === "rotate_view") {
      const angle = command.angle;
      if (angle !== 0 && angle !== 90 && angle !== 180 && angle !== 270) {
        throw new DisplayCommandError("invalid_input");
      }
      if (getState().tab === "3d") {
        dispatchSceneCamera({
          action: "rotate",
          azimuth_delta: (angle * Math.PI) / 180,
        });
      } else {
        setDisplayRotation(angle);
      }
    } else if (command.action === "reset_view") {
      if (getState().tab === "3d") {
        dispatchSceneCamera({ action: "reset" });
      } else {
        requestViewFit();
      }
    } else if (command.action === "set_display_mode") {
      const mode = command.mode;
      if (mode === "shower") setInteractionMode("shower");
      else if (mode === "interactor") setInteractionMode("interactor");
      else if (mode === "building") showBuildingModel();
      else throw new DisplayCommandError("invalid_input");
    } else if (command.action === "reveal_findings") {
      appliedReason = await applyRevealFindings(command);
    } else if (command.action !== "show_sheet") {
      throw new DisplayCommandError("unsupported_view_mode");
    } else if (command.view_mode === "playbook") {
      throw new DisplayCommandError("unsupported_view_mode");
    } else if (command.view_mode === "3d") {
      const projectId = command.project_id || state.projectId;
      const artifactRef = String(command.artifact_ref || "");
      if (artifactRef.startsWith(RENDER3D_REF_PREFIX) && projectId) {
        loadScenePackage(projectId, artifactRef, command.scene_scope ?? "project");
      } else if (projectId && getState().readiness?.interactive) {
        loadScenePackage(projectId, `${RENDER3D_REF_PREFIX}published`, "project");
      } else {
        set({ tab: "3d" });
      }
    } else if (command.view_mode === "2d") {
      const projectId = command.project_id || state.projectId;
      const drawingId = command.drawing_id;
      if (!drawingId) throw new DisplayCommandError("unknown_sheet");
      const kind = command.render_kind ?? (command.region_id ? "working_set" : "sheet");
      set({ loadError: null });
      if (kind === "working_set") {
        if (!command.region_id) throw new DisplayCommandError("unknown_region");
        await activateWorkingSet(projectId, drawingId, command.region_id);
      } else {
        await activateFullSheet(projectId, drawingId);
      }
      const after = getState();
      if (after.drawingId !== drawingId) throw new DisplayCommandError("unknown_sheet");
      if (kind === "working_set" && after.regionId !== command.region_id) {
        throw new DisplayCommandError("unknown_region");
      }
      if (after.loadError) throw new DisplayCommandError("sheet_render_failed");
    } else {
      throw new DisplayCommandError("unsupported_view_mode");
    }
    if (
      command.action !== "show_plan_check"
      && command.action !== "rotate_view"
      && command.action !== "reset_view"
      && command.action !== "set_display_mode"
      && command.action !== "reveal_findings"
    ) {
      const keepMode = getState().interactionMode;
      clearInteraction();
      if (keepMode === "interactor") {
        set({ interactionMode: "interactor" });
      }
    }
    await ackDisplayCommand(requestId, "applied", appliedReason);
  } catch (error) {
    let reason = "sheet_render_failed";
    if (error instanceof DisplayCommandError) reason = error.reason_code;
    else if (error instanceof BridgeError && error.code === "not_found") {
      reason = command.render_kind === "working_set" ? "unknown_region" : "unknown_sheet";
    } else if (error instanceof SyntaxError) {
      reason = "invalid_input";
    }
    await ackDisplayCommand(requestId, "failed", reason);
  }
}

async function loadRender(args: {
  projectId: string;
  drawingId: string;
  kind: RenderKind;
  regionId: string | null;
  paneId?: string;
}): Promise<void> {
  const targetId = resolvePaneId(args.paneId);
  const generation = paneGeneration(targetId);
  const token = generation.next();
  const rKey = sheetCacheKey(args.projectId, args.drawingId, args.kind, args.regionId, 96);
  const cachedRender = renderCache.get(rKey);
  const cachedHit = hitIndexCache.get(rKey);

  // Instant 1-frame swap when render metadata is already warm in memory
  if (cachedRender) {
    if (!viewMatches(getPane(targetId), args)) return;
    const resolvedUrl = cachedSheetSrc(cachedRender.png_url);
    if (!getDecodedSheetBitmap(cachedRender.png_url)) {
      void ensureDecodedSheet(cachedRender.png_url);
    }
    const pngSrc = safeSheetSrc(resolvedUrl, getPane(targetId).pngSrc, token);
    const hitReady = Boolean(
      cachedHit && isHitIndexReady(cachedHit) && hitIndexAlignedWithRender(cachedHit, cachedRender),
    );
    const initRot: DisplayRotation =
      cachedRender.pixel_size[1] > cachedRender.pixel_size[0] ? 90 : 0;
    applyPanePatch(targetId, {
      render: cachedRender,
      pngSrc,
      rendering: false,
      hitIndex: cachedHit ?? null,
      hitIndexStatus: cachedHit ? (hitReady ? "ready" : "unavailable") : (cachedRender.hit_index_status ?? "pending"),
      displayRotation: initRot,
      loadError: null,
    });
    if (targetId === state.activePaneId && state.loadError !== null) set({ loadError: null });
    void ensureStoredFindings(args.drawingId, { projectId: args.projectId });
    if (!cachedHit) {
      void ensureHitIndex(token, targetId);
    }
    return;
  }

  applyPanePatch(targetId, { rendering: true });
  if (targetId === state.activePaneId && state.loadError !== null) set({ loadError: null });
  // Kick off findings fetch in parallel with renderSheet instead of waiting serially
  void ensureStoredFindings(args.drawingId, { projectId: args.projectId });
  try {
    const render = await renderSheet({
      projectId: args.projectId,
      drawingId: args.drawingId,
      kind: args.kind,
      regionId: args.kind === "working_set" ? args.regionId : null,
      dpi: 96,
    });
    renderCache.set(rKey, render);
    const decoded = await ensureDecodedSheet(render.png_url);
    if (!generation.isCurrent(token)) return;
    if (!viewMatches(getPane(targetId), args)) return;
    const pngSrc = safeSheetSrc(decoded?.blobUrl ?? mediaUrl(render.png_url), getPane(targetId).pngSrc, token);
    const readyHit = hitIndexCache.get(rKey) ?? null;
    const hitReady = Boolean(
      readyHit && isHitIndexReady(readyHit) && hitIndexAlignedWithRender(readyHit, render),
    );
    const initRot: DisplayRotation = render.pixel_size[1] > render.pixel_size[0] ? 90 : 0;
    applyPanePatch(targetId, {
      render,
      pngSrc,
      rendering: false,
      hitIndex: readyHit,
      hitIndexStatus: readyHit ? (hitReady ? "ready" : "unavailable") : (render.hit_index_status ?? "pending"),
      displayRotation: initRot,
      loadError: null,
    });
    if (!readyHit) {
      await ensureHitIndex(token, targetId);
    }
  } catch (error) {
    if (!generation.isCurrent(token)) return;
    applyPanePatch(targetId, {
      rendering: false,
      loadError: error instanceof Error ? error.message : "render_failed",
    });
    if (targetId === state.activePaneId) {
      set({ loadError: error instanceof Error ? error.message : "render_failed" });
    }
  }
}

/**
 * Quietly pre-warms render PNG, off-thread ImageBitmap, hit-index, regions and findings
 * for a list of sheet drawing IDs (e.g. annotated sheets in a completed turn)
 * so clicking any sheet link switches instantaneously without a loading pause.
 */
export function prefetchSheetViews(drawingIds: readonly string[]): void {
  const projectId = state.projectId;
  if (!projectId || !drawingIds.length) return;
  const unique = [...new Set(drawingIds.map((id) => id.trim()).filter(Boolean))];
  if (!unique.length) return;

  const queue = unique.filter((did) => {
    const rKey = sheetCacheKey(projectId, did, "sheet", null, 96);
    const cachedRen = renderCache.get(rKey);
    const decoded = cachedRen ? Boolean(getDecodedSheetBitmap(cachedRen.png_url)) : false;
    return !prefetchInFlight.has(rKey) && (!cachedRen || !hitIndexCache.has(rKey) || !decoded);
  });
  if (!queue.length) return;

  const runOne = async (drawingId: string): Promise<void> => {
    const rKey = sheetCacheKey(projectId, drawingId, "sheet", null, 96);
    if (prefetchInFlight.has(rKey)) return;
    prefetchInFlight.add(rKey);
    try {
      if (getState().projectId !== projectId) return;
      const regKey = `${projectId}|${drawingId}`;
      const tasks: Promise<unknown>[] = [
        ensureStoredFindings(drawingId, { projectId }),
      ];
      if (!regionsCache.has(regKey)) {
        tasks.push(
          listRegions(projectId, drawingId)
            .then((res) => {
              regionsCache.set(regKey, res.regions);
            })
            .catch(() => undefined),
        );
      }
      if (!renderCache.has(rKey)) {
        tasks.push(
          renderSheet({ projectId, drawingId, kind: "sheet", regionId: null, dpi: 96 })
            .then((render) => {
              renderCache.set(rKey, render);
              return ensureDecodedSheet(render.png_url);
            })
            .catch(() => undefined),
        );
      } else {
        const cached = renderCache.get(rKey);
        if (cached) tasks.push(ensureDecodedSheet(cached.png_url));
      }
      if (!hitIndexCache.has(rKey)) {
        tasks.push(
          getHitIndex({ projectId, drawingId, kind: "sheet", regionId: null, dpi: 96 })
            .then((doc) => {
              rememberHitIndex(rKey, doc as HitIndexDocument);
            })
            .catch(() => undefined),
        );
      }
      await Promise.all(tasks);
    } finally {
      prefetchInFlight.delete(rKey);
    }
  };

  // Run at most 2 sheets concurrently so prefetch stays invisible to UI responsiveness
  let cursor = 0;
  const worker = async (): Promise<void> => {
    while (cursor < queue.length) {
      const next = queue[cursor++];
      if (getState().projectId !== projectId) return;
      await runOne(next);
    }
  };
  void Promise.all([worker(), worker()]);
}

export function prefetchSheetsByFormalNumbers(formalNumbers: readonly string[]): void {
  const ids: string[] = [];
  for (const num of formalNumbers) {
    const did = resolveDrawingIdByFormalNumber(num);
    if (did) ids.push(did);
  }
  if (ids.length) prefetchSheetViews(ids);
}

export async function bootstrap(): Promise<void> {
  if (!bootPromise) bootPromise = bootstrapOnce();
  return bootPromise;
}

async function bootstrapOnce(): Promise<void> {
  bindUiLifecycle();
  verifyCoordContract();
  try {
    const [projectsResult, health, catalog] = await Promise.all([
      listProjects(),
      getHealth().catch(() => null),
      listProviders().catch(() => ({ providers: [] })),
    ]);
    applyAvailableProviders(catalog.providers ?? []);
    const last = readLastCatalog();
    const lastProject = last
      ? projectsResult.projects.find((item) => item.project_id === last.projectId)
      : undefined;
    const preferredProject = lastProject ?? projectsResult.projects[0];
    if (!preferredProject) {
      set({ loadError: "no projects" });
      return;
    }
    const sheetsResult = await listSheets(preferredProject.project_id);
    const lastSheet = last?.drawingId
      ? sheetsResult.sheets.find((item) => item.drawing_id === last.drawingId)
      : undefined;
    const preferredSheet = lastSheet ?? sheetsResult.sheets[0];
    if (!preferredSheet) {
      set({
        projects: projectsResult.projects,
        projectId: preferredProject.project_id,
        loadError: "no sheets",
      });
      startUiChannel();
      return;
    }
    const [regionsResult, readiness] = await Promise.all([
      listRegions(preferredProject.project_id, preferredSheet.drawing_id),
      getReadiness3d(preferredProject.project_id).catch(() => null),
    ]);
    const bootView = bootstrapSheetView(
      preferredSheet.default_kind,
      preferredSheet.default_region_id,
      last?.regionId ?? null,
      regionsResult.regions,
      Boolean(lastProject && lastSheet),
    );
    set({
      projects: projectsResult.projects,
      projectId: preferredProject.project_id,
      sheets: sheetsResult.sheets,
      drawingId: preferredSheet.drawing_id,
      regions: regionsResult.regions,
      regionId: bootView.regionId,
      renderKind: bootView.kind,
      readiness,
      health,
      providers: health?.providers ?? null,
    });
    if (preferredSheet.default_kind !== "unavailable") {
      await loadRender({
        projectId: preferredProject.project_id,
        drawingId: preferredSheet.drawing_id,
        kind: bootView.kind,
        regionId: bootView.regionId,
      });
    }
    writeLastCatalog();
    startUiChannel();
    void loadSessions(preferredProject.project_id);
  } catch (error) {
    set({ loadError: error instanceof Error ? error.message : "bootstrap failed" });
    if (state.projectId) startUiChannel();
  }
}

function startUiChannel(): void {
  uiChannelReady = true;
  ensureUiEvents();
  void reportUiState();
}

export async function selectSheet(drawingId: string): Promise<void> {
  const sheet = state.sheets.find((item) => item.drawing_id === drawingId);
  if (!sheet) return;
  const { kind, regionId } = defaultSheetView(sheet.default_kind, sheet.default_region_id);
  const targetId = state.activePaneId;
  const generation = paneGeneration(targetId);
  const viewToken = generation.next();
  applyConversationPolicy({ kind: "view" });
  releasePaneFinding(targetId);
  try {
    const regionsResult = await listRegions(state.projectId, drawingId);
    if (!generation.isCurrent(viewToken)) return;
    applyPanePatch(targetId, {
      activeObject: null,
      selectionRegion: null,
      boxDraft: null,
      hitHint: null,
      findingHighlights: [],
    });
    applyPanePatch(targetId, {
      drawingId,
      regions: regionsResult.regions,
      regionId,
      renderKind: kind,
    });
    writeLastCatalog();
    if (sheet.default_kind !== "unavailable") {
      await loadRender({ projectId: state.projectId, drawingId, kind, regionId, paneId: targetId });
    }
    void reportUiState();
  } catch (error) {
    if (!generation.isCurrent(viewToken)) return;
    if (targetId === state.activePaneId) {
      set({ loadError: error instanceof Error ? error.message : "sheets failed" });
    }
  }
}

export async function selectWorkingSet(regionId: string): Promise<void> {
  const targetId = state.activePaneId;
  const generation = paneGeneration(targetId);
  const viewToken = generation.next();
  applyConversationPolicy({ kind: "view" });
  releasePaneFinding(targetId);
  applyPanePatch(targetId, {
    activeObject: null,
    selectionRegion: null,
    boxDraft: null,
    hitHint: null,
    findingHighlights: [],
    regionId,
    renderKind: "working_set",
  });
  writeLastCatalog();
  if (!generation.isCurrent(viewToken)) return;
  await loadRender({
    projectId: state.projectId,
    drawingId: getPane(targetId).drawingId,
    kind: "working_set",
    regionId,
    paneId: targetId,
  });
  void reportUiState();
}

export async function selectFullSheet(): Promise<void> {
  const targetId = state.activePaneId;
  const generation = paneGeneration(targetId);
  const viewToken = generation.next();
  applyConversationPolicy({ kind: "view" });
  releasePaneFinding(targetId);
  applyPanePatch(targetId, {
    activeObject: null,
    selectionRegion: null,
    boxDraft: null,
    hitHint: null,
    findingHighlights: [],
    renderKind: "sheet",
    regionId: null,
  });
  writeLastCatalog();
  if (!generation.isCurrent(viewToken)) return;
  await loadRender({
    projectId: state.projectId,
    drawingId: getPane(targetId).drawingId,
    kind: "sheet",
    regionId: null,
    paneId: targetId,
  });
  void reportUiState();
}

export function formatCanvasSelection(snapshot: AppState = state, drawingId = snapshot.drawingId): string {
  const sheet = snapshot.sheets.find((item) => item.drawing_id === drawingId);
  return sheet?.title ? sheetHeading(sheet.drawing_id, sheetNumberFor(drawingId, snapshot), sheet.title) : drawingId;
}

/** Formal sheet number ("06/33") once a finding, reveal, tool result or the sheet catalog has named it. */
export function sheetNumberFor(drawingId: string, snapshot: AppState = state): string | null {
  if (Object.hasOwn(snapshot.sheetNumbers, drawingId)) return snapshot.sheetNumbers[drawingId];
  const sheet = snapshot.sheets.find((item) => item.drawing_id === drawingId);
  return formalSheetNumber(sheet?.title_block_drawing_number);
}

function learnSheetNumbers(found: Readonly<Record<string, string>>): void {
  const fresh = Object.entries(found).filter(
    ([drawingId, number]) => drawingId && number && state.sheetNumbers[drawingId] !== number,
  );
  if (fresh.length) set({ sheetNumbers: { ...state.sheetNumbers, ...Object.fromEntries(fresh) } });
}

/** `reasoning_effort` on a create / post reply: what the agent host resolved for that route. */
function reportedEffort(reply: unknown, provider: SessionProvider): AppState["reasoningEffort"] {
  const effort = (reply as { reasoning_effort?: unknown } | null)?.reasoning_effort;
  return typeof effort === "string" && effort ? { provider, effort } : null;
}

/** Null when the send was abandoned while its session was being created; that session is not adopted. */
async function ensureSession(generation: number): Promise<string | null> {
  if (state.sessionId) return state.sessionId;
  const preset = SKILL_PRESETS[state.skillPreset];
  conversationProjectId = state.projectId;
  const targetProvider = normalizeProvider(state.provider);
  const effort = effectiveReasoningEffortFor(targetProvider);
  const created = await createSession({
    project_id: state.projectId,
    drawing_id: state.drawingId,
    region_id: sessionRegionId(state.renderKind, state.regionId),
    skill_ids: preset.skill_ids,
    allowed_object_types: preset.allowed_object_types,
    provider: targetProvider,
    ...(effort ? { reasoning_effort: effort } : {}),
    timeout_seconds: state.timeoutSeconds,
    import_ground: false,
  });
  if (generation !== sendGeneration) return null;
  const provider = normalizeProvider(created.provider);
  set({
    sessionId: created.session_id,
    provider,
    reasoningEffort: reportedEffort(created, provider),
    sessionStatus: created.status,
  });
  return created.session_id;
}

// Session creation can stall for tens of seconds on a cold runtime (e.g. the
// building-model re-import runs inside POST /sessions after an upgrade). Track
// in-flight sends so cancelChat, or anything that replaces the conversation,
// can abandon one before a session id exists.
let sendGeneration = 0;
let pendingSendItem: ChatItem | null = null;
/** Project the live conversation belongs to (its session's, or the one being created); null when there is none. */
let conversationProjectId: string | null = null;

/** Nothing the replaced conversation still has in flight may land in the next one; an unsent message goes back to the composer. */
function abandonPendingSend(): void {
  sendGeneration += 1;
  const pending = pendingSendItem;
  pendingSendItem = null;
  if (pending?.kind === "user" && !state.composer.trim()) set({ composer: pending.text });
}

export async function cancelChat(): Promise<void> {
  if (state.sending && !state.sessionId) {
    sendGeneration += 1;
    const pending = pendingSendItem;
    pendingSendItem = null;
    const restoredComposer =
      !state.composer.trim() && pending?.kind === "user" ? pending.text : state.composer;
    set({
      sending: false,
      composer: restoredComposer,
      chatItems: pending ? state.chatItems.filter((item) => item !== pending) : state.chatItems,
    });
    return;
  }
  if (!state.sessionId) return;
  try {
    await cancelSession(state.sessionId);
    set({ sending: false, sessionStatus: "idle", chatError: null });
  } catch (error) {
    set({
      chatError: error instanceof Error ? error.message : "cancel failed",
      sending: false,
    });
  }
}

export async function sendMessage(): Promise<void> {
  const typed = state.composer.trim();
  if (!typed || state.sending) return;
  const text = withPickContext(typed, state.activeObject);
  const generation = sendGeneration;
  const pending: ChatItem = { kind: "user", turn_id: "pending", text };
  pendingSendItem = pending;
  set({
    sending: true,
    loadError: null,
    chatError: null,
    composer: "",
    chatItems: [...state.chatItems, pending],
  });
  try {
    const sessionId = await ensureSession(generation);
    if (sessionId === null || generation !== sendGeneration) return;
    const provider = normalizeProvider(state.provider);
    const effort = effectiveReasoningEffortFor(provider);
    const posted = await postMessage(sessionId, {
      text,
      provider,
      ...(effort ? { reasoning_effort: effort } : {}),
      timeout_seconds: state.timeoutSeconds,
    });
    if (generation !== sendGeneration) {
      // Cancelled after the message already reached the kernel: stop the turn too.
      void cancelSession(sessionId).catch(() => undefined);
      return;
    }
    pendingSendItem = null;
    set({
      sending: false,
      sessionStatus: "running",
      reasoningEffort: reportedEffort(posted, provider) ?? state.reasoningEffort,
    });
    startPolling(sessionId);
    void loadSessions();
  } catch (error) {
    if (generation !== sendGeneration) return;
    pendingSendItem = null;
    const message =
      error instanceof BridgeError ? error.message : error instanceof Error ? error.message : "send failed";
    set({
      sending: false,
      chatError: message,
      composer: state.composer.trim() ? state.composer : typed,
      chatItems: state.chatItems.filter((item) => item !== pending),
    });
  }
}

export function hydrateTheme(): void {
  const settings = loadSettings();
  const desktopTheme = window.cdmDesktop?.theme;
  const next =
    settings.theme ??
    (desktopTheme === "light" || desktopTheme === "dark" ? desktopTheme : "dark");
  const resolved = { ...settings, theme: next };
  applySettingsToDocument(resolved);
  window.cdmDesktop?.setTheme(resolved.theme);
  syncDshTheme(resolved.theme);
  set({
    theme: resolved.theme,
    fontFamily: resolved.fontFamily,
    fontSizeBase: resolved.fontSizeBase,
    timeoutSeconds: resolved.timeoutSeconds,
    defaultProvider: resolved.defaultProvider,
    preferredReasoningEffort: resolved.reasoningEffort,
    reasoningEffortByProvider: resolved.reasoningEffortByProvider,
    provider: resolved.defaultProvider,
  });
}

async function adoptProject(projectId: string): Promise<void> {
  if (projectId === state.projectId) return;
  set({ ...idlePlanCheckPatch(null), ...idleFindingsPatch() });
  await reportUiState();
  const sheetsResult = await listSheets(projectId);
  const readiness = await getReadiness3d(projectId).catch(() => null);
  applyConversationPolicy({ kind: "project", conversation: conversationProjectId, to: projectId });
  set({ projectId, sheets: sheetsResult.sheets, readiness });
  ensureUiEvents();
}

export async function activateSheet(projectId: string, drawingId: string): Promise<void> {
  set({ tab: "2d" });
  await adoptProject(projectId);
  await selectSheet(drawingId);
}

export async function activateWorkingSet(
  projectId: string,
  drawingId: string,
  regionId: string,
): Promise<void> {
  if (projectId !== state.projectId || drawingId !== state.drawingId) {
    await activateSheet(projectId, drawingId);
  } else {
    set({ tab: "2d" });
  }
  await selectWorkingSet(regionId);
}

export async function activateFullSheet(projectId: string, drawingId: string): Promise<void> {
  if (projectId !== state.projectId) await adoptProject(projectId);
  const targetId = state.activePaneId;
  const rKey = sheetCacheKey(state.projectId, drawingId, "sheet", null, 96);
  const cachedRender = renderCache.get(rKey);
  const regKey = `${state.projectId}|${drawingId}`;
  const cachedRegions = regionsCache.get(regKey);

  // Fast atomic 1-commit path when the sheet render is already warm in memory
  if (cachedRender) {
    const generation = paneGeneration(targetId);
    const token = generation.next();
    applyConversationPolicy({ kind: "view" });
    const cachedHit = hitIndexCache.get(rKey) ?? null;
    const hitReady = Boolean(
      cachedHit && isHitIndexReady(cachedHit) && hitIndexAlignedWithRender(cachedHit, cachedRender),
    );
    const resolvedUrl = cachedSheetSrc(cachedRender.png_url);
    if (!getDecodedSheetBitmap(cachedRender.png_url)) {
      void ensureDecodedSheet(cachedRender.png_url);
    }
    const pngSrc = safeSheetSrc(resolvedUrl, getPane(targetId).pngSrc, token);
    const initRot: DisplayRotation =
      cachedRender.pixel_size[1] > cachedRender.pixel_size[0] ? 90 : 0;
    const panePatch: Partial<Omit<DisplayPane, "id">> = {
      drawingId,
      regions: cachedRegions ?? (drawingId === getPane(targetId).drawingId ? getPane(targetId).regions : []),
      renderKind: "sheet",
      regionId: null,
      render: cachedRender,
      pngSrc,
      rendering: false,
      hitIndex: cachedHit,
      hitIndexStatus: cachedHit ? (hitReady ? "ready" : "unavailable") : (cachedRender.hit_index_status ?? "pending"),
      displayRotation: initRot,
      activeObject: null,
      selectionRegion: null,
      boxDraft: null,
      hitHint: null,
      findingHighlights: [],
      loadError: null,
    };
    const panes = state.panes.map((pane) => (pane.id === targetId ? { ...pane, ...panePatch } : pane));
    set({
      tab: "2d",
      ...(state.activeFinding?.paneId === targetId ? { activeFinding: null } : {}),
      loadError: null,
      ...panePatch,
      panes,
    } as Partial<AppState>);
    writeLastCatalog();
    if (!cachedRegions) {
      void listRegions(state.projectId, drawingId)
        .then((res) => {
          regionsCache.set(regKey, res.regions);
          if (getState().projectId === state.projectId && getPane(targetId).drawingId === drawingId) {
            applyPanePatch(targetId, { regions: res.regions });
          }
        })
        .catch(() => undefined);
    }
    void ensureStoredFindings(drawingId, { projectId: state.projectId });
    if (!cachedHit) {
      void ensureHitIndex(token, targetId);
    }
    void reportUiState();
    return;
  }

  if (state.tab !== "2d") set({ tab: "2d" });
  if (drawingId !== state.drawingId) {
    if (cachedRegions) {
      set({ drawingId, regions: cachedRegions });
    } else {
      // Switch drawingId immediately and fetch regions in background so full-sheet render starts right away
      set({ drawingId, regions: [] });
      void listRegions(state.projectId, drawingId)
        .then((res) => {
          regionsCache.set(regKey, res.regions);
          if (getState().projectId === state.projectId && getState().drawingId === drawingId) {
            set({ regions: res.regions });
          }
        })
        .catch(() => undefined);
    }
  }
  await selectFullSheet();
}

async function restoreDrawing(args: {
  projectId: string;
  drawingId: string;
  regionId: string | null;
}): Promise<void> {
  const projectChanged = args.projectId !== state.projectId;
  const drawingChanged = args.drawingId !== state.drawingId;
  await adoptProject(args.projectId);
  const sheets = state.sheets;
  const sheet = sheets.find((item) => item.drawing_id === args.drawingId);
  const regionsResult =
    drawingChanged || projectChanged
      ? await listRegions(args.projectId, args.drawingId)
      : { regions: state.regions };
  const restored = restoredSessionView(args.regionId, regionsResult.regions);
  set({
    drawingId: args.drawingId,
    regions: regionsResult.regions,
    regionId: restored.regionId,
    renderKind: restored.kind,
    tab: "2d",
  });
  if (sheet?.default_kind === "unavailable" && restored.kind !== "working_set") return;
  await loadRender({
    projectId: args.projectId,
    drawingId: args.drawingId,
    kind: restored.kind,
    regionId: restored.kind === "working_set" ? restored.regionId : null,
  });
}

export async function openHistorySession(summary: SessionSummary): Promise<void> {
  stopPolling();
  abandonPendingSend();
  conversationProjectId = summary.project_id;
  clearInteraction();
  const pollGen = sessionPoll.generation;
  set({
    loadError: null,
    chatError: null,
    sessionId: summary.session_id,
    provider: normalizeProvider(summary.provider),
    chatItems: [],
    dshEvents: [],
    sessionStatus: "idle",
    sending: false,
  });
  try {
    await restoreDrawing({
      projectId: summary.project_id,
      drawingId: summary.drawing_id,
      regionId: summary.region_id,
    });
    if (sessionPoll.generation !== pollGen || getState().sessionId !== summary.session_id) return;
    const result = await getSessionEvents(summary.session_id, 0);
    if (sessionPoll.generation !== pollGen || getState().sessionId !== summary.session_id) return;
    set({
      chatItems: result.chat_items,
      dshEvents: result.dsh_events ?? [],
      sessionStatus: result.status,
      sessionId: summary.session_id,
    });
    learnSheetNumbers(sheetNumbersFromEvents(result.dsh_events ?? []));
    if (result.status === "running") startPolling(summary.session_id);
    void reportUiState();
  } catch (error) {
    if (sessionPoll.generation !== pollGen) return;
    set({ chatError: error instanceof Error ? error.message : "无法打开会话" });
  }
}

export async function startNewChat(): Promise<void> {
  stopPolling();
  abandonPendingSend();
  const generation = sendGeneration;
  conversationProjectId = state.projectId;
  set({
    sending: true,
    loadError: null,
    chatError: null,
    chatItems: [],
    dshEvents: [],
    findingOverlayVisible: false,
    activeFinding: null,
    revealedFindings: {},
  });
  try {
    const preset = SKILL_PRESETS[state.skillPreset];
    const targetProvider = normalizeProvider(state.provider);
    const effort = effectiveReasoningEffortFor(targetProvider);
    const created = await createSession({
      project_id: state.projectId,
      drawing_id: state.drawingId,
      region_id: sessionRegionId(state.renderKind, state.regionId),
      skill_ids: preset.skill_ids,
      allowed_object_types: preset.allowed_object_types,
      provider: targetProvider,
      ...(effort ? { reasoning_effort: effort } : {}),
      timeout_seconds: state.timeoutSeconds,
      import_ground: false,
    });
  if (generation !== sendGeneration) return;
  const provider = normalizeProvider(created.provider);
  set({
    sessionId: created.session_id,
    provider,
    reasoningEffort: reportedEffort(created, provider),
    sessionStatus: created.status,
    chatItems: [],
    dshEvents: [],
    sending: false,
    });
    void loadSessions();
  } catch (error) {
    if (generation !== sendGeneration) return;
    set({
      sending: false,
      chatError: error instanceof Error ? error.message : "无法创建会话",
    });
  }
}

export async function loadInbox(projectId = state.projectId): Promise<void> {
  if (!projectId) {
    set({ inbox: [], inboxLoading: false, inboxError: null });
    return;
  }
  set({ inboxLoading: true, inboxError: null });
  try {
    const result = await getInbox(projectId);
    if (getState().projectId !== projectId) return;
    set({
      inbox: result.entries ?? [],
      inboxLoading: false,
      inboxError: null,
    });
  } catch (error) {
    if (getState().projectId !== projectId) return;
    const unavailable =
      error instanceof BridgeError && (error.status === 404 || error.status === 405);
    set({
      inbox: [],
      inboxLoading: false,
      inboxError: unavailable
        ? "文件库暂不可用"
        : error instanceof Error
          ? error.message
          : "无法加载文件库",
    });
  }
}

export function refreshInbox(): Promise<void> {
  return loadInbox(state.projectId);
}

export async function loadSessions(projectId = state.projectId): Promise<void> {
  set({
    sessionsLoading: state.sessions.length === 0,
    sessionsError: null,
  });
  try {
    const result = await listSessions(projectId || undefined);
    const sessions = (result.sessions ?? []).filter((item) => {
      if (item.kind && item.kind !== "chat") return false;
      return !String(item.session_id).startsWith("deterministic:");
    });
    set({ sessions, sessionsLoading: false, sessionsError: null });
  } catch (error) {
    const unavailable =
      error instanceof BridgeError && (error.status === 404 || error.status === 405);
    set({
      sessions: [],
      sessionsLoading: false,
      sessionsError: unavailable
        ? "会话列表暂不可用"
        : error instanceof Error
          ? error.message
          : "无法加载会话",
    });
  }
}

const MEMBER_MARK_RE =
  /^(?:框架梁|次梁|楼板|连梁|框支梁|柱|板|梁)?(WKL|KZL|JZL|JLL|ATB|KL|LL|XL|LB|WB|KZ|GZ|JZ|KB|L|Q)[-_\s]*(\d+)([A-Za-z])?/i;

export function normalizeMemberId(raw: string | null | undefined): string | null {
  const text = String(raw || "")
    .normalize("NFKC")
    .replace(/\s+/g, "");
  if (!text) return null;
  const match = text.match(MEMBER_MARK_RE);
  if (!match) return null;
  return `${match[1]}${match[2]}${match[3] || ""}`.toUpperCase();
}

function planEnvelopeError(envelope: { status?: string; summary?: string; error?: { message?: string } | null }): string | null {
  if (envelope.status === "error") {
    return envelope.error?.message || envelope.summary || "方案接口失败";
  }
  return null;
}

function planDocFilename(doc: PlanDocumentCard | undefined): string | null {
  if (!doc) return null;
  return doc.original_name || doc.stored_name || doc.title || null;
}

function isInsufficientFinding(finding: PlanFindingCard): boolean {
  return (
    finding.severity === "insufficient"
    || finding.verdict === "insufficient"
    || finding.verdict === "unaligned_summary"
  );
}

function emptyPlanCheckCounts(): PlanCheckCounts {
  return {
    consistent: 0,
    deviation: 0,
    missing_in_drawing: 0,
    missing_in_plan: 0,
    p0: 0,
    p1: 0,
    p2: 0,
    insufficient: 0,
  };
}

function countPlanCheckFindings(findings: PlanFindingCard[]): PlanCheckCounts {
  const counts = emptyPlanCheckCounts();
  for (const finding of findings) {
    if (finding.severity === "P0") counts.p0 = (counts.p0 ?? 0) + 1;
    else if (finding.severity === "P1") counts.p1 = (counts.p1 ?? 0) + 1;
    else if (finding.severity === "P2") counts.p2 = (counts.p2 ?? 0) + 1;
    else if (finding.severity === "insufficient") counts.insufficient = (counts.insufficient ?? 0) + 1;
    const status = finding.status as PlanFindingStatus;
    if (status === "consistent" || status === "deviation" || status === "missing_in_drawing" || status === "missing_in_plan") {
      counts[status] = (counts[status] ?? 0) + 1;
    }
  }
  return counts;
}

function mergePlanCheckCounts(raw: PlanCheckCounts | null | undefined, findings: PlanFindingCard[]): PlanCheckCounts {
  return { ...countPlanCheckFindings(findings), ...(raw || {}) };
}

function filterIssueOnly(findings: PlanFindingCard[], issueOnly: boolean): PlanFindingCard[] {
  if (!issueOnly) return findings;
  return findings.filter((item) => item.status !== "consistent");
}

function derivePlanCheckEmptyReason(
  open: boolean,
  entryId: string | null,
  findings: PlanFindingCard[],
  counts: PlanCheckCounts | null,
): PlanCheckEmptyReason {
  if (!open) return entryId ? "idle" : "no_doc";
  if (findings.length) {
    return findings.every(isInsufficientFinding) ? "insufficient" : "no_issues";
  }
  const insufficient = counts?.insufficient ?? 0;
  const issues = (counts?.deviation ?? 0) + (counts?.missing_in_plan ?? 0) + (counts?.p0 ?? 0) + (counts?.p1 ?? 0);
  if (insufficient > 0 && issues === 0) return "insufficient";
  return "no_issues";
}

function applyPlanCheckPayload(args: {
  filename: string | null;
  entryId: string | null;
  findings: PlanFindingCard[];
  counts?: PlanCheckCounts | null;
  issueOnly?: boolean;
}): void {
  const findings = filterIssueOnly(args.findings, args.issueOnly !== false);
  const counts = mergePlanCheckCounts(args.counts, findings);
  set({
    planCheckOpen: true,
    planCheckFilename: args.filename,
    planCheckEntryId: args.entryId,
    planCheckFindings: findings,
    planCheckCounts: counts,
    planCheckEmptyReason: derivePlanCheckEmptyReason(true, args.entryId, findings, counts),
    planFindings: findings,
    planFindingCounts: counts,
    drawerPane: "plan",
    leftDrawerOpen: true,
    drawerFocus: "left",
  });
}

function resolvePlanCheckEntryId(command: DisplayCommand): string | null {
  if (typeof command.inbox_entry_id === "string" && command.inbox_entry_id) {
    return command.inbox_entry_id;
  }
  const name = command.plan_filename || command.original_name || command.stored_name || "";
  if (!name) return state.planActiveEntryId;
  const hit = state.planDocs.find((doc) => doc.original_name === name || doc.stored_name === name);
  return hit?.inbox_entry_id ?? state.planActiveEntryId;
}

async function applyShowPlanCheck(command: DisplayCommand): Promise<void> {
  const filename =
    (typeof command.plan_filename === "string" && command.plan_filename)
    || (typeof command.original_name === "string" && command.original_name)
    || (typeof command.stored_name === "string" && command.stored_name)
    || null;
  const entryId = resolvePlanCheckEntryId(command);
  const findings = Array.isArray(command.findings) ? command.findings : [];
  applyPlanCheckPayload({
    filename,
    entryId,
    findings,
    counts: command.summary_counts ?? null,
    issueOnly: command.issue_only,
  });
  if (entryId && entryId !== state.planActiveEntryId) {
    set({
      planActiveEntryId: entryId,
      planActiveFindingId: null,
      planActiveSectionPath: null,
      planFocusQuote: null,
    });
    await loadPlanSections(entryId);
  }
}

function idlePlanCheckPatch(entryId: string | null): Partial<AppState> {
  // Local close. reportUiState must follow so the 1.2.0 snapshot sends plan_check: null.
  return {
    planCheckOpen: false,
    planCheckFilename: null,
    planCheckEntryId: null,
    planCheckFindings: [],
    planCheckCounts: null,
    planCheckEmptyReason: entryId ? "idle" : "no_doc",
    planFindings: [],
    planFindingCounts: null,
  };
}

export function setDrawerPane(pane: DrawerPane): void {
  set({
    drawerPane: pane,
    leftDrawerOpen: true,
    drawerFocus: "left",
    ...(pane !== "plan"
      ? {
          planPreviewTarget: null,
          planPreviewDoc: null,
          planPreviewLoading: false,
          planPreviewError: null,
          planPreviewActiveCommentId: null,
        }
      : {}),
  });
  if (pane === "plan" && state.projectId) {
    void loadPlanDocs(state.projectId);
    void loadPlanAnnotations(state.projectId);
  }
}

let planPreviewRequestSeq = 0;
let planPreviewFocusSeq = 0;

function samePlanPreviewTarget(a: PlanPreviewTarget | null, b: PlanPreviewTarget | null): boolean {
  if (!a || !b || a.source !== b.source) return false;
  return a.source === "annotation"
    ? b.source === "annotation" && a.name === b.name
    : b.source === "inbox" && a.id === b.id;
}

function blockPlainText(block: PlanPreviewBlock): string {
  if (block.kind === "heading") return block.text || block.segments.map((s) => s.text).join("");
  if (block.kind === "paragraph") return block.segments.map((s) => s.text).join("");
  if (block.kind === "table") {
    return block.rows
      .flatMap((row) => row.flatMap((cell) => cell.paragraphs.map((p) => p.segments.map((s) => s.text).join(""))))
      .join(" ");
  }
  return block.media_name;
}

function extractMatchTokens(raw: string): string[] {
  const s = (raw || "").trim();
  if (!s) return [];
  const tokens = new Set<string>();
  // Engineering grades / elevations / sheet numbers / section numbers (e.g. C35, P8, 7.750, 01/33, 1.3)
  const alnum = s.match(/[A-Za-z]{1,4}\d+(?:\.\d+)?|\d+\.\d+|\d+\/\d+/g) ?? [];
  for (const tok of alnum) tokens.add(tok.toUpperCase());
  // 2-char Chinese bigrams for engineering terms
  const zhRuns = s.match(/[\u4e00-\u9fff]{2,}/g) ?? [];
  for (const run of zhRuns) {
    for (let i = 0; i < run.length - 1; i++) {
      tokens.add(run.slice(i, i + 2));
    }
  }
  return [...tokens];
}

function scoreOverlap(queryText: string, candidateText: string): number {
  const q = queryText.replace(/\s+/g, "");
  const c = candidateText.replace(/\s+/g, "");
  if (!q || !c) return 0;
  let score = 0;
  if (q.length >= 4 && c.includes(q)) score += 30;
  const qTokens = extractMatchTokens(queryText);
  if (!qTokens.length) return score;
  const cUpper = candidateText.toUpperCase();
  for (const tok of qTokens) {
    if (cUpper.includes(tok)) {
      score += /^[A-Z]\d|\d\.\d|\d+\/\d+/.test(tok) ? 6 : 2;
    }
  }
  return score;
}

function firstCommentInDocOrder(doc: PlanPreviewDocument): PlanPreviewComment | null {
  if (!doc.comments.length) return null;
  const blockOrder = new Map<string, number>();
  doc.blocks.forEach((b, idx) => blockOrder.set(b.id, idx));
  const sorted = [...doc.comments].sort((a, b) => {
    const ai = a.block_id ? (blockOrder.get(a.block_id) ?? 1e9) : 1e9;
    const bi = b.block_id ? (blockOrder.get(b.block_id) ?? 1e9) : 1e9;
    return ai - bi;
  });
  return sorted[0] ?? doc.comments[0] ?? null;
}

function resolvePreviewFocus(
  doc: PlanPreviewDocument,
  options?: PlanPreviewOpenOptions,
): { commentId: string | null; blockId: string | null; quote: string | null } {
  if (options?.focusCommentId) {
    const exact = doc.comments.find((c) => c.id === options.focusCommentId);
    if (exact) return { commentId: exact.id, blockId: exact.block_id, quote: null };
  }

  const queryParts = [
    options?.focusQuote ?? "",
    options?.focusTitle ?? "",
    options?.focusReason ?? "",
    options?.focusSection ?? "",
  ].filter(Boolean);
  const queryCombined = queryParts.join(" ");

  if (queryCombined) {
    const blockTextById = new Map<string, string>();
    for (const block of doc.blocks) blockTextById.set(block.id, blockPlainText(block));

    if (doc.comments.length > 0) {
      let bestComment: PlanPreviewComment | null = null;
      let bestScore = 0;
      for (const comment of doc.comments) {
        const anchorText = comment.block_id ? (blockTextById.get(comment.block_id) ?? "") : "";
        let score = scoreOverlap(queryCombined, `${comment.text} ${anchorText}`);
        if (options?.focusQuote) {
          score += scoreOverlap(options.focusQuote, `${comment.text} ${anchorText}`) * 2;
        }
        if (score > bestScore) {
          bestScore = score;
          bestComment = comment;
        }
      }
      if (bestComment && bestScore > 0) {
        return { commentId: bestComment.id, blockId: bestComment.block_id, quote: options?.focusQuote ?? null };
      }
    }

    // Fallback: locate matching block in document body (for unannotated original plan or unmatched quote)
    let bestBlock: PlanPreviewBlock | null = null;
    let bestBlockScore = 0;
    for (const block of doc.blocks) {
      const text = blockTextById.get(block.id) ?? "";
      let score = 0;
      if (options?.focusQuote) score += scoreOverlap(options.focusQuote, text) * 2;
      if (options?.focusSection) score += scoreOverlap(options.focusSection, text);
      if (score > bestBlockScore) {
        bestBlockScore = score;
        bestBlock = block;
      }
    }
    if (bestBlock && bestBlockScore > 0) {
      return {
        commentId: bestBlock.comment_ids[0] ?? null,
        blockId: bestBlock.id,
        quote: options?.focusQuote ?? null,
      };
    }
  }

  const shouldFocusFirst = options?.focusFirstComment ?? (doc.comments.length > 0);
  if (shouldFocusFirst) {
    const first = firstCommentInDocOrder(doc);
    if (first) return { commentId: first.id, blockId: first.block_id, quote: null };
  }

  return { commentId: doc.comments[0]?.id ?? null, blockId: null, quote: null };
}

export async function loadPlanAnnotations(projectId = state.projectId): Promise<void> {
  if (!projectId) {
    set({
      planAnnotations: [],
      planAnnotationsLoading: false,
      planAnnotationsError: null,
    });
    return;
  }
  set({ planAnnotationsLoading: true, planAnnotationsError: null });
  try {
    const result = await listPlanAnnotations(projectId);
    if (getState().projectId !== projectId) return;
    set({
      planAnnotations: result.items ?? [],
      planAnnotationsLoading: false,
      planAnnotationsError: null,
    });
  } catch (error) {
    if (getState().projectId !== projectId) return;
    set({
      planAnnotationsLoading: false,
      planAnnotationsError: error instanceof Error ? error.message : "无法加载批注版方案",
    });
  }
}

export async function deletePlanAnnotationItem(storedName: string): Promise<boolean> {
  const projectId = state.projectId;
  if (!projectId || !storedName) return false;
  try {
    await deletePlanAnnotation(projectId, storedName);
    if (getState().projectId !== projectId) return false;
    const remaining = state.planAnnotations.filter((item) => item.stored_name !== storedName);
    const closingCurrent =
      state.planPreviewTarget?.source === "annotation" &&
      state.planPreviewTarget.name === storedName;
    set({
      planAnnotations: remaining,
      planAnnotationsError: null,
      ...(closingCurrent
        ? {
            planPreviewTarget: null,
            planPreviewDoc: null,
            planPreviewLoading: false,
            planPreviewError: null,
            planPreviewActiveCommentId: null,
            planPreviewCollapsed: false,
            planPreviewFocusRequest: null,
          }
        : {}),
    });
    return true;
  } catch (error) {
    if (getState().projectId !== projectId) return false;
    set({
      planAnnotationsError: error instanceof Error ? error.message : "删除批注版方案失败",
    });
    return false;
  }
}

export async function openPlanPreview(
  target: PlanPreviewTarget,
  options?: PlanPreviewOpenOptions,
): Promise<void> {
  const projectId = state.projectId;
  if (!projectId) return;

  // Reuse already-loaded document when targeting the same file
  if (
    samePlanPreviewTarget(state.planPreviewTarget, target) &&
    state.planPreviewDoc &&
    !state.planPreviewLoading
  ) {
    const resolved = resolvePreviewFocus(state.planPreviewDoc, options);
    const seq = ++planPreviewFocusSeq;
    set({
      drawerPane: "plan",
      leftDrawerOpen: true,
      drawerFocus: "left",
      planPreviewCollapsed: false,
      planPreviewActiveCommentId: resolved.commentId ?? state.planPreviewActiveCommentId,
      planPreviewFocusRequest:
        resolved.commentId || resolved.blockId
          ? { seq, commentId: resolved.commentId, blockId: resolved.blockId, quote: resolved.quote }
          : state.planPreviewFocusRequest,
    });
    return;
  }

  const reqId = ++planPreviewRequestSeq;
  set({
    drawerPane: "plan",
    leftDrawerOpen: true,
    drawerFocus: "left",
    planPreviewTarget: target,
    planPreviewLoading: true,
    planPreviewError: null,
    planPreviewActiveCommentId: null,
    planPreviewCollapsed: false,
    planPreviewFocusRequest: null,
    ...(target.source === "inbox" ? { planActiveEntryId: target.id } : {}),
  });
  try {
    const doc = await getPlanPreview(projectId, target);
    if (reqId !== planPreviewRequestSeq || getState().projectId !== projectId) return;
    const resolved = resolvePreviewFocus(doc, options);
    const seq = resolved.commentId || resolved.blockId ? ++planPreviewFocusSeq : 0;
    set({
      planPreviewDoc: doc,
      planPreviewLoading: false,
      planPreviewError: null,
      planPreviewActiveCommentId: resolved.commentId,
      planPreviewFocusRequest: seq
        ? { seq, commentId: resolved.commentId, blockId: resolved.blockId, quote: resolved.quote }
        : null,
    });
  } catch (error) {
    if (reqId !== planPreviewRequestSeq || getState().projectId !== projectId) return;
    set({
      planPreviewDoc: null,
      planPreviewLoading: false,
      planPreviewError: error instanceof Error ? error.message : "无法加载方案文档预览",
    });
  }
}

export async function openAnnotatedPlanPreview(storedName: string, label?: string): Promise<void> {
  const projectId = state.projectId;
  if (!projectId || !storedName) return;
  if (!state.planAnnotations.some((item) => item.stored_name === storedName)) {
    void loadPlanAnnotations(projectId);
  }
  await openPlanPreview(
    {
      source: "annotation",
      name: storedName,
      label: label || storedName.replace(/\.docx$/i, ""),
    },
    { focusFirstComment: true },
  );
}

export function closePlanPreview(): void {
  planPreviewRequestSeq += 1;
  set({
    planPreviewTarget: null,
    planPreviewDoc: null,
    planPreviewLoading: false,
    planPreviewError: null,
    planPreviewActiveCommentId: null,
    planPreviewCollapsed: false,
    planPreviewFocusRequest: null,
  });
}

export function setPlanPreviewCollapsed(collapsed: boolean): void {
  if (!state.planPreviewTarget) return;
  set({ planPreviewCollapsed: collapsed });
}

export function restorePlanPreview(): void {
  if (!state.planPreviewTarget) return;
  const activeId = state.planPreviewActiveCommentId;
  const activeComment = activeId
    ? state.planPreviewDoc?.comments.find((c) => c.id === activeId) ?? null
    : null;
  const seq = activeComment ? ++planPreviewFocusSeq : 0;
  set({
    drawerPane: "plan",
    leftDrawerOpen: true,
    drawerFocus: "left",
    planPreviewCollapsed: false,
    ...(seq && activeComment
      ? { planPreviewFocusRequest: { seq, commentId: activeComment.id, blockId: activeComment.block_id } }
      : {}),
  });
}

export function setPlanPreviewActiveComment(commentId: string | null): void {
  set({ planPreviewActiveCommentId: commentId });
}

function normalizeSheetNumber(raw: string): string {
  const m = raw.trim().match(/^0*(\d+)\s*\/\s*0*(\d+)$/);
  return m ? `${Number(m[1])}/${Number(m[2])}` : raw.trim();
}

function resolveDrawingIdByFormalNumber(formalNumber: string): string | null {
  const wanted = normalizeSheetNumber(formalNumber);
  for (const [drawingId, num] of Object.entries(state.sheetNumbers)) {
    if (normalizeSheetNumber(num) === wanted) return drawingId;
  }
  for (const sheet of state.sheets) {
    if (sheet.title_block_drawing_number && normalizeSheetNumber(sheet.title_block_drawing_number) === wanted) {
      return sheet.drawing_id;
    }
  }
  for (const group of state.findingIndex.groups) {
    if (group.drawing_number && normalizeSheetNumber(group.drawing_number) === wanted) {
      return group.drawing_id;
    }
  }
  // Fallback: match common official-structure sheet titles when sheetNumbers hasn't learned this sheet yet
  const titleHints: Record<string, string[]> = {
    "1/33": ["结构施工图设计总说明"],
    "2/33": ["结构常用构造大样图"],
    "4/33": ["地下室工程结构设计总说明"],
    "5/33": ["基础平面图"],
    "6/33": ["水池处筏板基础底板配筋图"],
  };
  const hints = titleHints[wanted];
  if (hints) {
    const hit = state.sheets.find((sheet) => hints.some((h) => (sheet.title || "").includes(h)));
    if (hit) return hit.drawing_id;
  }
  return null;
}

function findBestMarkForComment(marks: FindingMark[], commentText: string): FindingMark | null {
  if (!marks.length) return null;
  if (!commentText.trim() || marks.length === 1) return marks[0];
  let best = marks[0];
  let bestScore = -1;
  for (const mark of marks) {
    const candidate = `${mark.title || ""} ${mark.label || ""} ${mark.plan_quote || ""} ${mark.reason || ""}`;
    const score = scoreOverlap(commentText, candidate);
    if (score > bestScore) {
      bestScore = score;
      best = mark;
    }
  }
  return best;
}

export async function openSheetByDrawingId(
  drawingId: string,
  options?: { revealFindings?: boolean },
): Promise<boolean> {
  const projectId = state.projectId;
  const targetId = drawingId.trim();
  if (!projectId || !targetId) return false;

  const showFindings = options?.revealFindings !== false;
  const targetPaneId = state.activePaneId;

  // Pre-compute target viewFocus BEFORE activating the sheet when findings are already warm,
  // tagging viewFocus explicitly with targetId so Canvas2D lands directly on the red boxes in 1 frame.
  let preQueuedFocus = false;
  let nextViewFocus: ViewFocusRequest | null = null;
  if (showFindings) {
    const warmMarks = marksForDrawing(targetId);
    const warmBoxes = warmMarks.flatMap((mark) => mark.boxes);
    const rKey = sheetCacheKey(projectId, targetId, "sheet", null, 96);
    const warmView = hitIndexCache.get(rKey)?.view_xyxy ?? renderCache.get(rKey)?.world_xyxy ?? null;
    if (warmBoxes.length > 0 && warmView) {
      const preFocus = focusFrameForBoxes(warmBoxes, warmView);
      if (preFocus) {
        viewFocusSeq += 1;
        nextViewFocus = { seq: viewFocusSeq, drawingId: targetId, frames: [preFocus] };
        preQueuedFocus = true;
      }
    }
  }

  // Batch drawer collapse + finding overlay + pre-queued focus into a single store update
  const panesWithFocus = nextViewFocus
    ? state.panes.map((pane) => (pane.id === targetPaneId ? { ...pane, viewFocus: nextViewFocus } : pane))
    : state.panes;
  set({
    ...(state.planPreviewTarget && !state.planPreviewCollapsed ? { planPreviewCollapsed: true } : {}),
    ...(showFindings ? { findingOverlayVisible: true } : {}),
    activeFinding: null,
    loadError: null,
    ...(nextViewFocus ? { viewFocus: nextViewFocus, panes: panesWithFocus } : {}),
  });

  let paneId: string;
  try {
    paneId = await showSheetForFinding({ projectId, drawingId: targetId, regionId: null, box: null });
  } catch (error) {
    set({ loadError: error instanceof Error ? error.message : "无法打开图纸" });
    return false;
  }
  if (getState().projectId !== projectId) return false;

  if (showFindings) {
    if (!preQueuedFocus) {
      await ensureStoredFindings(targetId);
      if (getState().projectId !== projectId) return false;
      const marks = marksForDrawing(targetId);
      const allBoxes = marks.flatMap((mark) => mark.boxes);
      if (allBoxes.length > 0) {
        const focus = focusFrameForBoxes(allBoxes, worldFrame(paneId)?.view ?? null);
        if (focus) requestViewFocus([focus], paneId, targetId);
      }
    }
    void reportUiState();
  }
  return true;
}

export async function openSheetByFormalNumber(
  formalNumber: string,
  hint?: { commentId?: string; commentText?: string },
): Promise<boolean> {
  const projectId = state.projectId;
  if (!projectId) return false;
  const drawingId = resolveDrawingIdByFormalNumber(formalNumber);
  if (!drawingId) return false;

  const targetPaneId = state.activePaneId;
  const warmMarks = marksForDrawing(drawingId);
  const warmMatched = findBestMarkForComment(warmMarks, hint?.commentText ?? "");
  const rKey = sheetCacheKey(projectId, drawingId, "sheet", null, 96);
  const warmView = hitIndexCache.get(rKey)?.view_xyxy ?? renderCache.get(rKey)?.world_xyxy ?? null;
  let nextViewFocus: ViewFocusRequest | null = null;
  if (warmMatched && warmView) {
    const preFocus = focusFrameForBoxes(warmMatched.boxes, warmView);
    if (preFocus) {
      viewFocusSeq += 1;
      nextViewFocus = { seq: viewFocusSeq, drawingId, frames: [preFocus] };
    }
  }

  // Collapse the floating Word preview drawer into a compact restore pill and pre-queue focus in one commit
  const panesWithFocus = nextViewFocus
    ? state.panes.map((pane) => (pane.id === targetPaneId ? { ...pane, viewFocus: nextViewFocus } : pane))
    : state.panes;
  set({
    ...(state.planPreviewTarget
      ? {
          planPreviewCollapsed: true,
          ...(hint?.commentId ? { planPreviewActiveCommentId: hint.commentId } : {}),
        }
      : {}),
    findingOverlayVisible: true,
    loadError: null,
    ...(nextViewFocus ? { viewFocus: nextViewFocus, panes: panesWithFocus } : {}),
  });

  let paneId: string;
  try {
    paneId = await showSheetForFinding({ projectId, drawingId, regionId: null, box: null });
  } catch (error) {
    set({ loadError: error instanceof Error ? error.message : "无法打开图纸" });
    return false;
  }
  if (getState().projectId !== projectId) return false;

  if (warmMatched) {
    set({ activeFinding: { drawingId, findingId: warmMatched.finding_id, paneId } });
    if (!nextViewFocus) {
      const focus = focusFrameForBoxes(warmMatched.boxes, worldFrame(paneId)?.view ?? null);
      if (focus) requestViewFocus([focus], paneId, drawingId);
    }
    void reportUiState();
    return true;
  }

  await ensureStoredFindings(drawingId);
  if (getState().projectId !== projectId) return false;

  const marks = marksForDrawing(drawingId);
  const matched = findBestMarkForComment(marks, hint?.commentText ?? "");
  if (matched) {
    set({ activeFinding: { drawingId, findingId: matched.finding_id, paneId } });
    const focus = focusFrameForBoxes(matched.boxes, worldFrame(paneId)?.view ?? null);
    if (focus) requestViewFocus([focus], paneId, drawingId);
    void reportUiState();
  }
  return true;
}

export async function loadPlanDocs(projectId = state.projectId): Promise<void> {
  if (!projectId) {
    set({
      planDocs: [],
      planSections: [],
      planMentions: [],
      planSummary: null,
      planLoading: false,
      planError: null,
      planActiveEntryId: null,
      ...idlePlanCheckPatch(null),
    });
    void reportUiState();
    return;
  }
  set({ planLoading: true, planError: null });
  try {
    const envelope = await listPlans(projectId);
    if (getState().projectId !== projectId) return;
    const failed = planEnvelopeError(envelope);
    const documents = envelope.data?.documents ?? envelope.data?.items ?? [];
    set({
      planDocs: documents,
      planSummary: envelope.summary ?? null,
      planLoading: false,
      planError: failed,
    });
    const keep = documents.some((item) => item.inbox_entry_id === state.planActiveEntryId);
    if (documents.length && !keep) {
      await selectPlanDocument(documents[0].inbox_entry_id);
    } else if (!documents.length) {
      set({
        planActiveEntryId: null,
        planSections: [],
        planMentions: [],
        ...idlePlanCheckPatch(null),
      });
      void reportUiState();
    }
  } catch (error) {
    if (getState().projectId !== projectId) return;
    set({
      planDocs: [],
      planLoading: false,
      planError: error instanceof Error ? error.message : "无法加载方案列表",
    });
  }
}

export async function selectPlanDocument(entryId: string): Promise<void> {
  set({
    planActiveEntryId: entryId,
    planActiveFindingId: null,
    planActiveSectionPath: null,
    planFocusQuote: null,
    drawerPane: "plan",
    leftDrawerOpen: true,
    drawerFocus: "left",
    ...idlePlanCheckPatch(entryId),
  });
  await loadPlanSections(entryId);
  await reportUiState();
}

export async function loadPlanSections(entryId = state.planActiveEntryId): Promise<void> {
  const projectId = state.projectId;
  if (!projectId || !entryId) {
    set({ planSections: [] });
    return;
  }
  try {
    const envelope = await listPlanSections(projectId, entryId);
    if (getState().projectId !== projectId) return;
    const failed = planEnvelopeError(envelope);
    set({
      planSections: envelope.data?.sections ?? envelope.data?.items ?? [],
      planError: failed ?? state.planError,
    });
  } catch (error) {
    if (getState().projectId !== projectId) return;
    set({
      planSections: [],
      planError: error instanceof Error ? error.message : "无法加载章节",
    });
  }
}

export async function runPlanCrossCheck(entryId = state.planActiveEntryId): Promise<void> {
  const projectId = state.projectId;
  if (!projectId) return;
  set({ planLoading: true, planError: null });
  try {
    const envelope = await crossCheckPlans(projectId, entryId ? { inbox_entry_id: entryId } : {});
    if (getState().projectId !== projectId) return;
    const failed = planEnvelopeError(envelope);
    const raw = envelope.data?.findings ?? envelope.data?.items ?? [];
    const doc = state.planDocs.find((item) => item.inbox_entry_id === entryId);
    applyPlanCheckPayload({
      filename: planDocFilename(doc) ?? state.planCheckFilename,
      entryId: entryId ?? null,
      findings: raw,
      counts: envelope.data?.summary_counts ?? null,
      issueOnly: true,
    });
    set({
      planSummary: envelope.summary ?? state.planSummary,
      planLoading: false,
      planError: failed,
    });
    void reportUiState();
  } catch (error) {
    if (getState().projectId !== projectId) return;
    set({
      ...idlePlanCheckPatch(entryId ?? null),
      planLoading: false,
      planError: error instanceof Error ? error.message : "无法对账",
    });
    void reportUiState();
  }
}

export function focusPlanQuote(args: {
  sectionPath?: string | null;
  quote?: string | null;
  findingId?: string | null;
}): void {
  set({
    drawerPane: "plan",
    leftDrawerOpen: true,
    drawerFocus: "left",
    planActiveSectionPath: args.sectionPath ?? state.planActiveSectionPath,
    planFocusQuote: args.quote ?? null,
    planActiveFindingId: args.findingId ?? state.planActiveFindingId,
  });
}

function highlightNeedle(query: string): string {
  return query.normalize("NFKC").replace(/[\s\-_]/g, "").toUpperCase();
}

function entityHighlightText(entity: HitEntity): string {
  const extra = entity as HitEntity & { text?: string | null };
  return String(entity.label || extra.text || "");
}

function matchHighlightEntities(index: HitIndexDocument | null, query: string): HitEntity[] {
  if (!index || !isHitIndexReady(index) || !query) return [];
  const needle = highlightNeedle(query);
  const norm = normalizeMemberId(query);
  return index.entities.filter((entity) => {
    if (entity.kind && entity.kind !== "text" && entity.kind !== "dimension") return false;
    const label = entityHighlightText(entity);
    if (!label) return false;
    const folded = highlightNeedle(label);
    if (folded === needle || (norm && highlightNeedle(label) === highlightNeedle(norm))) return true;
    return Boolean(norm && normalizeMemberId(label) === norm);
  });
}

// A plan finding highlights what it matched by label; nobody clicked, so this
// pick carries no point and the backend keeps using the bbox centre.
function entityToActive(entity: HitEntity, label: string): UiActiveObject {
  return activeObjectFromHit(entity, {
    drawing_id: state.drawingId,
    region_id: state.regionId,
    point: null,
    kind: "text",
    label,
  });
}

function applyHighlightQuery(query: string, finding: PlanFindingCard): void {
  const matches = matchHighlightEntities(state.hitIndex, query);
  if (matches.length) {
    set({
      findingHighlights: matches,
      activeObject: entityToActive(matches[0], query),
      hitHint: null,
    });
    return;
  }
  const box = normalizeWorldBox(finding.ground_ref?.bbox);
  if (box) {
    // Only a highlight: active_object ids must be cad-entity:{drawing}:{handle},
    // and a fabricated one makes every /ui/state post fail validation.
    set({
      findingHighlights: [{
        object_id: `plan-locate:${finding.finding_id}`,
        handle: null,
        instance_id: null,
        dxf: null,
        kind: "text",
        bbox: box,
        label: query,
      }],
      activeObject: null,
      hitHint: null,
    });
    void reportUiState();
    return;
  }
  set({
    findingHighlights: [],
    hitHint: "本页 hit-index 无该号",
  });
}

export async function activatePlanFinding(finding: PlanFindingCard): Promise<void> {
  focusPlanQuote({
    sectionPath: finding.plan_ref?.section_path,
    quote: finding.plan_ref?.quote || null,
    findingId: finding.finding_id,
  });
  await showFindingOnSheet(finding);
}

export async function showFindingOnSheet(finding: PlanFindingCard): Promise<void> {
  const locate = finding.locate || {};
  const drawingId = locate.drawing_id || finding.ground_ref?.drawing_id || "";
  const regionId = locate.region_id || finding.ground_ref?.region_id || "";
  const query = locate.highlight_query || finding.member_id_norm || "";
  set({
    planActiveFindingId: finding.finding_id,
    tab: "2d",
    leftDrawerOpen: true,
    drawerFocus: "left",
  });
  if (drawingId && drawingId !== state.drawingId) {
    if (regionId) {
      await activateWorkingSet(state.projectId, drawingId, regionId);
    } else {
      await activateSheet(state.projectId, drawingId);
    }
  } else {
    set({ tab: "2d" });
  }
  applyHighlightQuery(query, finding);
}

export async function mentionPlanFromPick(label: string | null | undefined): Promise<void> {
  const memberId = normalizeMemberId(label);
  if (!memberId || !state.projectId) return;
  try {
    const envelope = await searchPlans(state.projectId, {
      member_id: memberId,
      inbox_entry_id: state.planActiveEntryId || undefined,
    });
    if (planEnvelopeError(envelope)) return;
    const hits = envelope.data?.hits ?? envelope.data?.items ?? [];
    if (!hits.length) return;
    const first = hits[0];
    set({
      drawerPane: "plan",
      leftDrawerOpen: true,
      drawerFocus: "left",
      planMentions: hits,
      planActiveSectionPath: first.section_path ?? null,
      planFocusQuote: first.quote ?? null,
    });
  } catch {
    /* pick reverse-lookup is best-effort */
  }
}

// ── Review findings (docs/review-findings-spec.md §3–§7) ─────────────────────

const PLAN_INTAKE_POLL_MS = [1500, 2500, 4000, 6000, 8000, 10_000, 12_000, 15_000];

function ownEntry<T>(record: Record<string, T>, key: string): T | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}

function isRouteUnavailable(error: unknown): boolean {
  return error instanceof BridgeError && (error.status === 404 || error.status === 405);
}

/** Also orphans in-flight finding requests; only call it while committing the reset. */
function idleFindingsPatch(): Partial<AppState> {
  storedFindingsTokens.clear();
  findingIndexSeq += 1;
  planUploadSeq += 1;
  return {
    revealedFindings: {},
    storedFindings: {},
    findingIndex: EMPTY_FINDING_INDEX,
    sheetNumbers: {},
    activeFinding: null,
    planUpload: IDLE_PLAN_UPLOAD,
  };
}

function releasePaneFinding(paneId: string): void {
  if (state.activeFinding?.paneId === paneId) set({ activeFinding: null });
}

function shownDrawingIds(): string[] {
  return [...new Set(state.panes.map((pane) => pane.drawingId).filter(Boolean))];
}

function patchStoredFindings(drawingId: string, entry: StoredFindingsEntry): void {
  set({ storedFindings: { ...state.storedFindings, [drawingId]: entry } });
}

/** Stored and revealed marks for one sheet, revealed copies winning per finding_id. */
export function marksForDrawing(drawingId: string, snapshot: AppState = state): FindingMark[] {
  return mergeMarks(
    ownEntry(snapshot.storedFindings, drawingId)?.items ?? [],
    ownEntry(snapshot.revealedFindings, drawingId)?.items ?? [],
  );
}

export async function ensureStoredFindings(
  drawingId: string,
  options: { force?: boolean; projectId?: string; keepItems?: FindingMark[] } = {},
): Promise<void> {
  const projectId = options.projectId ?? state.projectId;
  if (!projectId || !drawingId || projectId !== state.projectId) return;
  const cached = ownEntry(state.storedFindings, drawingId);
  if (cached && cached.status !== "error" && !options.force) return;
  const token = ++storedFindingsSeq;
  storedFindingsTokens.set(drawingId, token);
  const keepItems = options.keepItems ?? cached?.items ?? [];
  patchStoredFindings(drawingId, { status: "loading", items: keepItems, error: null });
  let entry: StoredFindingsEntry;
  try {
    const result = await listReviewFindings(projectId, drawingId);
    entry = { status: "ready", items: normalizeStoredFindings(result, drawingId), error: null };
  } catch (error) {
    const unavailable = isRouteUnavailable(error);
    entry = {
      status: unavailable ? "unavailable" : "error",
      items: keepItems,
      error: unavailable ? null : error instanceof Error ? error.message : "无法加载问题标注",
    };
  }
  if (state.projectId !== projectId || storedFindingsTokens.get(drawingId) !== token) return;
  storedFindingsTokens.delete(drawingId);
  patchStoredFindings(drawingId, entry);
  learnSheetNumbers(sheetNumbersOf(entry.items));
  if (drawingId === state.drawingId) void reportUiState();
}

/** Drops every cached sheet list; sheets on screen refetch in place without blanking. */
function invalidateStoredFindings(): void {
  const previous = state.storedFindings;
  storedFindingsTokens.clear();
  set({ storedFindings: {} });
  for (const drawingId of shownDrawingIds()) {
    void ensureStoredFindings(drawingId, { keepItems: ownEntry(previous, drawingId)?.items });
  }
}

/**
 * Leaves the active pane alone when it already shows the requested view;
 * otherwise loads it. A working set that does not contain `box` falls back to
 * the full sheet so the marks are never off-frame.
 */
async function showSheetForFinding(args: {
  projectId: string;
  drawingId: string;
  regionId: string | null;
  box: WorldBox | null;
}): Promise<string> {
  const pane = getPane();
  const showing =
    args.projectId === state.projectId
    && pane.drawingId === args.drawingId
    && pane.render !== null
    && !pane.rendering
    && !pane.loadError
    && (args.regionId
      ? pane.renderKind === "working_set" && pane.regionId === args.regionId
      : pane.renderKind === "sheet");
  if (showing) {
    if (state.tab !== "2d") set({ tab: "2d" });
    return pane.id;
  }
  if (args.regionId) {
    await activateWorkingSet(args.projectId, args.drawingId, args.regionId);
    const frame = worldFrame();
    if (args.box && frame && !boxInsideView(args.box, frame.view)) {
      await activateFullSheet(args.projectId, args.drawingId);
    }
  } else {
    await activateFullSheet(args.projectId, args.drawingId);
  }
  return state.activePaneId;
}

async function applyRevealFindings(command: DisplayCommand): Promise<string | null> {
  const parsed = normalizeRevealCommand(command);
  if (!parsed.ok) throw new DisplayCommandError(parsed.reason);
  const reveal = parsed.reveal;
  const projectId = reveal.project_id || state.projectId;
  if (!projectId) throw new DisplayCommandError("unknown_sheet");
  if (projectId === state.projectId) {
    if (state.sheets.length > 0 && !state.sheets.some((sheet) => sheet.drawing_id === reveal.drawing_id)) {
      throw new DisplayCommandError("unknown_sheet");
    }
    // A reveal normally follows record_review_findings: refresh cached lists in place
    // without blanking marks on the sheet the user is currently viewing.
    invalidateStoredFindings();
  }
  const allBoxes = reveal.items.flatMap((item) => item.boxes);
  // Keep the user's current canvas/3D view intact instead of jumping sheets mid-run.
  // Marked sheets are surfaced as clickable links in 「本轮标注与产出」 and warmed silently below.
  const matchingPane =
    state.tab === "2d" && projectId === state.projectId
      ? state.panes.find((pane) => pane.drawingId === reveal.drawing_id) ?? null
      : null;
  set({
    revealedFindings: applyRevealMode(
      state.revealedFindings,
      {
        request_id: reveal.request_id,
        drawing_id: reveal.drawing_id,
        items: reveal.items,
        focus_finding_id: reveal.focus_finding_id,
      },
      reveal.overlay_mode,
    ),
    findingOverlayVisible: true,
    ...(matchingPane && state.activeFinding?.drawingId === reveal.drawing_id ? { activeFinding: null } : {}),
  });
  learnSheetNumbers({
    ...sheetNumbersOf(reveal.items),
    ...(reveal.drawing_number ? { [reveal.drawing_id]: reveal.drawing_number } : {}),
  });
  if (projectId === state.projectId) {
    void ensureStoredFindings(reveal.drawing_id);
    void loadFindingIndex();
    prefetchSheetViews([reveal.drawing_id]);
  }
  const drawable = allBoxes.length > 0;
  return matchingPane && drawable && !hitIndexAlignedWithRender(matchingPane.hitIndex, matchingPane.render)
    ? "findings_unaligned"
    : null;
}

function listedFinding(findingId: string, drawingId: string): FindingMark | null {
  const group = state.findingIndex.groups.find((item) => item.drawing_id === drawingId);
  return group?.marks.find((mark) => mark.finding_id === findingId) ?? null;
}

/** 问题 list click: open that sheet in full, fit the finding, open its popover. */
export async function revealStoredFinding(findingId: string, drawingId: string): Promise<void> {
  const projectId = state.projectId;
  if (!projectId || !findingId || !drawingId) return;
  const listed = listedFinding(findingId, drawingId);
  set({ findingOverlayVisible: true, loadError: null });
  let paneId: string;
  try {
    paneId = await showSheetForFinding({ projectId, drawingId, regionId: null, box: null });
  } catch (error) {
    set({ loadError: error instanceof Error ? error.message : "无法打开图纸" });
    return;
  }
  const pane = getPane(paneId);
  if (state.projectId !== projectId || pane.drawingId !== drawingId || pane.loadError) return;
  const entry = ownEntry(state.storedFindings, drawingId);
  if (listed && !entry?.items.some((item) => item.finding_id === findingId)) {
    // The sheet's cached list predates this finding; draw it now, refetch behind it.
    const items = mergeMarks(entry?.items ?? [], [listed]);
    patchStoredFindings(drawingId, { status: entry?.status ?? "loading", items, error: null });
    void ensureStoredFindings(drawingId, { force: true, keepItems: items });
  }
  set({ activeFinding: { drawingId, findingId, paneId } });
  const target = marksForDrawing(drawingId).find((mark) => mark.finding_id === findingId) ?? listed;
  const focus = target ? focusFrameForBoxes(target.boxes, worldFrame(paneId)?.view ?? null) : null;
  if (focus) requestViewFocus([focus], paneId);
  void reportUiState();
}

/**
 * 3D component card → 2D: open the component's source sheet in full, highlight
 * the CAD entities it was read from and bring them into view. Reuses the path a
 * finding takes to its sheet, so a sheet that is already showing is left alone.
 */
export async function openSceneSource(source: SceneSourcePayload): Promise<SourceJumpOutcome> {
  const projectId = state.projectId;
  const drawingId = projectId
    ? chooseSourceDrawing(source.drawing_ids, state.sheets.map((sheet) => sheet.drawing_id))
    : null;
  const finish = (outcome: SourceJumpOutcome, opened: string | null): SourceJumpOutcome => {
    const text = sourceJumpHint(outcome, source.label);
    set({ sceneSourceNote: text ? { text, drawingId: opened } : null });
    return outcome;
  };
  if (!projectId || !drawingId) return finish({ status: "unknown_drawing" }, null);
  set({ loadError: null, sceneSourceNote: null });
  let paneId: string;
  try {
    paneId = await showSheetForFinding({ projectId, drawingId, regionId: null, box: null });
  } catch (error) {
    set({ loadError: error instanceof Error ? error.message : "无法打开图纸" });
    return finish({ status: "unknown_drawing" }, null);
  }
  const superseded = (): boolean => {
    const pane = getPane(paneId);
    return state.projectId !== projectId || pane.drawingId !== drawingId || Boolean(pane.loadError);
  };
  if (superseded()) return { status: "unknown_drawing" };
  if (!source.handles.length) return finish({ status: "opened_without_handles" }, drawingId);
  if (!isHitIndexReady(getPane(paneId).hitIndex)) await ensureHitIndex(undefined, paneId);
  if (superseded()) return { status: "unknown_drawing" };
  const pane = getPane(paneId);
  const index = pane.hitIndex;
  if (!index || !isHitIndexReady(index) || !hitIndexAlignedWithRender(index, pane.render)) {
    return finish({ status: "opened_without_index" }, drawingId);
  }
  const matches = matchSourceEntities(index.entities, source.handles);
  if (!matches.length) {
    applyPanePatch(paneId, { findingHighlights: [] });
    return finish({ status: "opened_no_match", wanted: source.handles.length }, drawingId);
  }
  applyPanePatch(paneId, { findingHighlights: matches });
  const focus = focusFrameForBoxes(matches.map((entity) => entity.bbox), worldFrame(paneId)?.view ?? null);
  if (focus) requestViewFocus([focus], paneId);
  void reportUiState();
  return finish({ status: "highlighted", matched: matches.length, wanted: source.handles.length }, drawingId);
}

export function setFindingOverlayVisible(visible: boolean): void {
  if (state.findingOverlayVisible === visible) return;
  set(visible ? { findingOverlayVisible: true } : { findingOverlayVisible: false, activeFinding: null });
  void reportUiState();
}

export function selectFindingMark(findingId: string, paneId?: string): void {
  const targetId = resolvePaneId(paneId);
  const drawingId = getPane(targetId).drawingId;
  if (!drawingId || !findingId) return;
  if (targetId !== state.activePaneId) setActivePane(targetId);
  const current = state.activeFinding;
  if (current?.findingId === findingId && current.drawingId === drawingId && current.paneId === targetId) return;
  set({ activeFinding: { drawingId, findingId, paneId: targetId } });
  void reportUiState();
}

/** Escape handler: true when an on-screen popover was closed. */
export function clearActiveFinding(): boolean {
  const current = state.activeFinding;
  if (!current) return false;
  const onScreen = state.panes.some((pane) => pane.id === current.paneId && pane.drawingId === current.drawingId);
  set({ activeFinding: null });
  void reportUiState();
  return onScreen;
}

function resolvePlanSectionPath(label: string): string {
  const compact = (value: string) => value.replace(/\s+/g, "");
  const target = compact(label);
  const hit = state.planSections.find(
    (section) => compact(section.path) === target || compact(`${section.path}${section.title ?? ""}`) === target,
  );
  return hit?.path ?? label;
}

export async function focusFindingInPlan(
  mark: Pick<FindingMark, "plan_quote" | "plan_section" | "plan_title" | "title" | "reason" | "inbox_entry_id">,
): Promise<void> {
  const projectId = state.projectId;
  if (!projectId) return;

  if (!state.planAnnotations.length) {
    await loadPlanAnnotations(projectId);
    if (getState().projectId !== projectId) return;
  }

  let target: PlanPreviewTarget | null = null;
  if (state.planPreviewTarget?.source === "annotation") {
    target = state.planPreviewTarget;
  } else if (state.planAnnotations.length > 0) {
    const latest = state.planAnnotations[0];
    target = { source: "annotation", name: latest.stored_name, label: latest.title };
  } else if (mark.inbox_entry_id) {
    if (!state.planDocs.some((doc) => doc.inbox_entry_id === mark.inbox_entry_id)) {
      await loadPlanDocs(projectId);
      if (getState().projectId !== projectId) return;
    }
    const doc = state.planDocs.find((d) => d.inbox_entry_id === mark.inbox_entry_id);
    target = {
      source: "inbox",
      id: mark.inbox_entry_id,
      label: doc?.original_name || doc?.title || mark.plan_title || "施工方案",
    };
  } else {
    if (!state.planDocs.length) {
      await loadPlanDocs(projectId);
      if (getState().projectId !== projectId) return;
    }
    const firstDoc = state.planDocs[0];
    if (firstDoc) {
      target = {
        source: "inbox",
        id: firstDoc.inbox_entry_id,
        label: firstDoc.original_name || firstDoc.title || "施工方案",
      };
    }
  }

  if (!target) {
    set({ drawerPane: "plan", leftDrawerOpen: true, drawerFocus: "left" });
    return;
  }

  await openPlanPreview(target, {
    focusQuote: mark.plan_quote,
    focusSection: mark.plan_section,
    focusTitle: mark.title,
    focusReason: mark.reason,
  });
}

export async function loadFindingIndex(): Promise<void> {
  const projectId = state.projectId;
  if (!projectId) return;
  const token = ++findingIndexSeq;
  set({ findingIndex: { ...state.findingIndex, status: "loading", error: null } });
  try {
    const result = await listReviewFindings(projectId);
    if (token !== findingIndexSeq || state.projectId !== projectId) return;
    const listing = groupFindingsByDrawing(result, state.sheets.map((sheet) => sheet.drawing_id));
    set({
      findingIndex: {
        status: "ready",
        groups: listing.groups,
        unplaced: listing.unplaced,
        total: listing.total,
        error: null,
      },
    });
    learnSheetNumbers(Object.fromEntries(listing.groups.flatMap((group) => (
      group.drawing_number ? [[group.drawing_id, group.drawing_number]] : []
    ))));
  } catch (error) {
    if (token !== findingIndexSeq || state.projectId !== projectId) return;
    if (isRouteUnavailable(error)) {
      set({ findingIndex: { ...EMPTY_FINDING_INDEX, status: "unavailable" } });
      return;
    }
    set({
      findingIndex: {
        ...state.findingIndex,
        status: "error",
        error: error instanceof Error ? error.message : "无法加载问题列表",
      },
    });
  }
}

/** 问题 tab refresh: the list plus every sheet's marks. */
export async function refreshFindings(): Promise<void> {
  invalidateStoredFindings();
  await loadFindingIndex();
}

type PlanIntakeResult = { status: "pending" | "ingested" | "failed"; message: string | null };

function documentPlans(result: ProjectDocumentsResult | null | undefined): ProjectPlanDocument[] {
  if (Array.isArray(result?.plans)) return result.plans;
  const nested = (result as { data?: { plans?: unknown } } | null | undefined)?.data?.plans;
  return Array.isArray(nested) ? (nested as ProjectPlanDocument[]) : [];
}

function sectionCountText(count: number | null | undefined): string | null {
  return typeof count === "number" && count > 0 ? `${count} 节` : null;
}

async function readPlanIntake(projectId: string, entryId: string, name: string): Promise<PlanIntakeResult> {
  const matches = (doc: { inbox_entry_id?: string | null; original_name?: string | null }) =>
    entryId ? doc.inbox_entry_id === entryId : doc.original_name === name;
  if (!documentsRouteMissing) {
    try {
      const plan = documentPlans(await listProjectDocuments(projectId)).find(matches);
      const status = String(plan?.intake_status ?? "").toLowerCase();
      if (status === "ingested") return { status: "ingested", message: sectionCountText(plan?.section_count) };
      if (status === "failed") return { status: "failed", message: plan?.intake_error || null };
      return { status: "pending", message: null };
    } catch (error) {
      if (!isRouteUnavailable(error)) return { status: "pending", message: null };
      documentsRouteMissing = true;
    }
  }
  try {
    const envelope = await listPlans(projectId);
    const doc = (envelope.data?.documents ?? envelope.data?.items ?? []).find(matches);
    return doc
      ? { status: "ingested", message: sectionCountText(doc.section_count) }
      : { status: "pending", message: null };
  } catch {
    return { status: "pending", message: null };
  }
}

/** 文件 tab upload: inbox POST, then poll intake for about a minute. */
export async function uploadInboxFile(file: File): Promise<void> {
  if (/\.docx$/i.test(file.name)) {
    await uploadPlan(file);
    return;
  }
  const projectId = state.projectId;
  if (!projectId) return;
  const token = ++planUploadSeq;
  const name = file.name;
  if (!/\.(dwg|dxf|pdf|txt|md)$/i.test(name)) {
    set({
      planUpload: {
        status: "failed",
        name,
        entryId: null,
        message: "支持 .dwg / .dxf / .docx / .pdf / .txt / .md",
      },
    });
    return;
  }
  set({ planUpload: { status: "uploading", name, entryId: null, message: null } });
  try {
    const result = await uploadPlanDocument(projectId, file);
    if (token !== planUploadSeq || state.projectId !== projectId) return;
    set({
      planUpload: {
        status: "ingested",
        name,
        entryId: String(result.entry_id || "") || null,
        message: null,
      },
    });
    void loadInbox(projectId);
  } catch (error) {
    if (token !== planUploadSeq || state.projectId !== projectId) return;
    const message = isRouteUnavailable(error)
      ? "文件库暂不可用"
      : error instanceof Error
        ? error.message
        : "上传失败";
    set({ planUpload: { status: "failed", name, entryId: null, message } });
  }
}

export async function uploadPlan(file: File): Promise<void> {
  const projectId = state.projectId;
  if (!projectId) return;
  const token = ++planUploadSeq;
  const name = file.name;
  if (!/\.docx$/i.test(name)) {
    set({ planUpload: { status: "failed", name, entryId: null, message: "只支持 .docx" } });
    return;
  }
  set({ planUpload: { status: "uploading", name, entryId: null, message: null } });
  let entryId: string;
  try {
    entryId = String((await uploadPlanDocument(projectId, file)).entry_id || "");
  } catch (error) {
    if (token !== planUploadSeq) return;
    const message = isRouteUnavailable(error)
      ? "文件库暂不可用"
      : error instanceof Error
        ? error.message
        : "上传失败";
    set({ planUpload: { status: "failed", name, entryId: null, message } });
    return;
  }
  const current = () => token === planUploadSeq && state.projectId === projectId;
  if (!current()) return;
  set({ planUpload: { status: "processing", name, entryId: entryId || null, message: null } });
  void loadInbox(projectId);
  for (const delay of PLAN_INTAKE_POLL_MS) {
    await new Promise<void>((resolve) => window.setTimeout(resolve, delay));
    if (!current()) return;
    const intake = await readPlanIntake(projectId, entryId, name);
    if (!current()) return;
    if (intake.status === "pending") continue;
    set({ planUpload: { status: intake.status, name, entryId: entryId || null, message: intake.message } });
    void loadInbox(projectId);
    if (state.planActiveEntryId) void loadPlanDocs(projectId);
    return;
  }
  set({ planUpload: { status: "timeout", name, entryId: entryId || null, message: null } });
}

export async function openUploadedPlan(): Promise<void> {
  const projectId = state.projectId;
  const entryId = state.planUpload.entryId;
  if (!projectId) return;
  await loadPlanDocs(projectId);
  if (state.projectId !== projectId) return;
  if (entryId && state.planDocs.some((doc) => doc.inbox_entry_id === entryId)) {
    await selectPlanDocument(entryId);
  } else {
    setDrawerPane("plan");
  }
}

export function dismissPlanUpload(): void {
  planUploadSeq += 1;
  set({ planUpload: IDLE_PLAN_UPLOAD });
}
