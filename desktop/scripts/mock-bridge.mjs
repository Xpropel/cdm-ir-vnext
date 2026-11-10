#!/usr/bin/env node
/**
 * DEV-ONLY mock of the CDM-IR desktop bridge.
 * Serves contract §6 shapes plus a sample PNG so the renderer can be
 * visually tested without cdm_ir.vnext.server. Not used by production.
 * desktop/scripts/dev.sh starts the real Python bridge instead.
 */
import { deflateSync } from "node:zlib";
import { createServer } from "node:http";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash, randomUUID } from "node:crypto";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "../..");
const HOST = "127.0.0.1";
const ENV_PORT = Number(process.env.CADH_BRIDGE_PORT || process.env.CDM_MOCK_BRIDGE_PORT || process.env.CDM_DESKTOP_BRIDGE_PORT || "");
const PORTS = Number.isInteger(ENV_PORT) && ENV_PORT > 0
  ? [ENV_PORT]
  : [18765, 18766, 18767, 18768, 18769, 18770, 18771, 18772, 18773, 18774, 18775];
const RUNTIME_DIR = process.env.CADH_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || process.env.CDM_DESKTOP_RUNTIME_DIR || join(REPO_ROOT, ".runtime");

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    c ^= buf[i];
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  }
  return (c ^ 0xffffffff) >>> 0;
}

function u32(n) {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n >>> 0);
  return b;
}

function chunk(type, data) {
  const t = Buffer.from(type);
  const crc = crc32(Buffer.concat([t, data]));
  return Buffer.concat([u32(data.length), t, data, u32(crc)]);
}

function makeSamplePng(width = 960, height = 600) {
  const raw = Buffer.alloc((width * 3 + 1) * height);
  const set = (x, y, r, g, b) => {
    if (x < 0 || y < 0 || x >= width || y >= height) return;
    const i = y * (width * 3 + 1) + 1 + x * 3;
    raw[i] = r;
    raw[i + 1] = g;
    raw[i + 2] = b;
  };
  for (let y = 0; y < height; y += 1) {
    raw[y * (width * 3 + 1)] = 0;
    for (let x = 0; x < width; x += 1) set(x, y, 8, 12, 20);
  }
  const line = (x0, y0, x1, y1, r, g, b) => {
    const steps = Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0));
    for (let i = 0; i <= steps; i += 1) {
      set(Math.round(x0 + ((x1 - x0) * i) / steps), Math.round(y0 + ((y1 - y0) * i) / steps), r, g, b);
    }
  };
  for (let i = 0; i < 6; i += 1) {
    const x = 80 + i * 140;
    line(x, 40, x, height - 40, 46, 230, 214);
  }
  for (let i = 0; i < 6; i += 1) {
    const y = 50 + i * 90;
    line(50, y, width - 50, y, 46, 230, 214);
  }
  line(80, 140, 780, 140, 90, 140, 190);
  line(80, 320, 780, 320, 90, 140, 190);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const SAMPLE_PNG = makeSamplePng();
const MOCK_VIEW = [-154386.62, -16595.78, -119296.53, 5134.26];
const MOCK_PIXELS = [960, 600];
const MOCK_PAD = Math.min(MOCK_VIEW[2] - MOCK_VIEW[0], MOCK_VIEW[3] - MOCK_VIEW[1]) * 0.004;

function pngToWorld(pngX, pngY) {
  const [xmin, ymin, xmax, ymax] = MOCK_VIEW;
  const [width, height] = MOCK_PIXELS;
  const u = pngX / width;
  const v = pngY / height;
  return [xmin + u * (xmax - xmin), ymax - v * (ymax - ymin)];
}

function textEntity(drawingId, handle, label, x, y) {
  const [wx, wy] = pngToWorld(x, y);
  const pad = Math.max(MOCK_PAD, 80);
  return {
    object_id: `cad-entity:${drawingId}:${handle}`,
    handle,
    instance_id: null,
    dxf: "TEXT",
    kind: "text",
    bbox: [wx - pad, wy - pad, wx + pad, wy + pad],
    label,
  };
}

function lineEntity(drawingId, handle, x0, y0, x1, y1, label = null) {
  const [wx0, wy0] = pngToWorld(x0, y0);
  const [wx1, wy1] = pngToWorld(x1, y1);
  const xmin = Math.min(wx0, wx1);
  const ymin = Math.min(wy0, wy1);
  const xmax = Math.max(wx0, wx1);
  const ymax = Math.max(wy0, wy1);
  const row = {
    object_id: `cad-entity:${drawingId}:${handle}`,
    handle,
    instance_id: null,
    dxf: "LINE",
    kind: "stroke",
    bbox: [xmin, ymin, xmax, ymax],
  };
  if (label) row.label = label;
  return row;
}

// Full sheets with an aligned (presenter_cache) index, so finding marks draw;
// every other full sheet stays compiler_preview to exercise the unaligned hint.
const ALIGNED_FULL_SHEETS = new Set(["example-structure:B03"]);

function fullSheetAligned(projectId, drawingId) {
  return ALIGNED_FULL_SHEETS.has(`${projectId}:${drawingId}`);
}

function mockHitIndex(projectId, drawingId, kind, regionId, dpi) {
  if (kind === "sheet" && !fullSheetAligned(projectId, drawingId)) {
    return {
      schema_version: "1.0.0",
      project_id: projectId,
      drawing_id: drawingId,
      kind: "sheet",
      region_id: null,
      dpi,
      source: "compiler_preview",
      cache_key: "",
      view_xyxy: MOCK_VIEW,
      pixel_size: MOCK_PIXELS,
      y_axis: "up",
      coordinate_frame: "world",
      pick_pad_world: MOCK_PAD,
      alignment: "unavailable",
      entities: [],
    };
  }
  const entities = [];
  for (let i = 0; i < 6; i += 1) {
    const x = 80 + i * 140;
    entities.push(lineEntity(drawingId, `V${i}`, x, 40, x, 560));
    const y = 50 + i * 90;
    entities.push(lineEntity(drawingId, `H${i}`, 50, y, 910, y));
  }
  entities.push(lineEntity(drawingId, "AXIS-3", 80, 40, 80, 560, "3"));
  entities.push(lineEntity(drawingId, "AXIS-A", 50, 50, 910, 50, "A"));
  entities.push(lineEntity(drawingId, "BEAM0", 80, 140, 780, 140));
  entities.push(lineEntity(drawingId, "BEAM1", 80, 320, 780, 320));
  entities.push(textEntity(drawingId, "LB2", "LB2", 220, 200));
  entities.push(textEntity(drawingId, "KL1", "KL1", 360, 140));
  entities.push(textEntity(drawingId, "LB1", "LB1", 500, 260));
  const sheet = kind === "sheet";
  return {
    schema_version: "1.0.0",
    project_id: projectId,
    drawing_id: drawingId,
    kind: sheet ? "sheet" : "working_set",
    region_id: sheet ? null : regionId || "主体1",
    dpi,
    source: sheet ? "presenter_cache" : "shower_cache",
    cache_key: "mock-hit-index",
    view_xyxy: MOCK_VIEW,
    pixel_size: MOCK_PIXELS,
    y_axis: "up",
    coordinate_frame: "world",
    pick_pad_world: MOCK_PAD,
    alignment: "render_view",
    entities,
  };
}
const UI_STATE_SCHEMA_VERSIONS = new Set(["1.0.0", "1.1.0", "1.2.0", "1.3.0"]);
const FINDING_OVERLAY_KEYS = new Set([
  "drawing_id",
  "visible",
  "shown_finding_ids",
  "active_finding_id",
  "revealed_request_id",
]);
const UI_STATE_KEYS = new Set([
  "schema_version",
  "client_id",
  "session_ref",
  "project_id",
  "connected",
  "view_mode",
  "drawing_id",
  "region_id",
  "render_kind",
  "sheet_title",
  "viewport",
  "readiness_3d",
  "last_command",
  "interaction_mode",
  "interaction_tool",
  "active_object",
  "selection_region",
  "rotation",
  "display_mode",
  "updated_at",
  "plan_check",
  "finding_overlay",
]);
const INTERACTION_MODES = new Set(["shower", "interactor"]);
const DISPLAY_MODES = new Set(["shower", "interactor", "building"]);
const INTERACTION_TOOLS = new Set(["pick", "box"]);

const builtinCatalog = [
  { id: "scripted", display_name: "Scripted（演示）", kind: "scripted", available: true, model: "scripted" },
  { id: "cursor-cli", display_name: "Cursor（cursor-agent）", kind: "cli", available: true, model: "cursor-grok-4.6-xhigh-fast" },
  { id: "codex-cli", display_name: "Codex（codex CLI）", kind: "cli", available: true },
  { id: "deepseek-chat", display_name: "DeepSeek Chat（官方现名 deepseek-v4-flash）", kind: "deepseek", available: false, model: "deepseek-chat" },
  { id: "deepseek-reasoner", display_name: "DeepSeek Reasoner", kind: "deepseek", available: false, model: "deepseek-reasoner" },
  { id: "deepseek-v4-flash", display_name: "DeepSeek V4 Flash", kind: "deepseek", available: false, model: "deepseek-v4-flash" },
  { id: "deepseek-v4-pro", display_name: "DeepSeek V4 Pro", kind: "deepseek", available: false, model: "deepseek-v4-pro" },
];
const customProviders = [
  {
    id: "my-proxy",
    display_name: "院内代理",
    base_url: "https://llm.example.com/v1",
    model: "deepseek-chat",
    timeout_seconds: 180,
    api_key_ref: "file:my-proxy",
    kind: "openai_compat",
  },
];
const credentialStore = new Map();

function fingerprint(secret) {
  const text = String(secret || "");
  return text.length >= 4 ? text.slice(-4) : "";
}

function publicCustom(record) {
  return {
    id: record.id,
    display_name: record.display_name,
    base_url: record.base_url,
    model: record.model,
    timeout_seconds: record.timeout_seconds,
    api_key_ref: record.api_key_ref,
    kind: "openai_compat",
  };
}

function catalogProviders() {
  const deepseekOn = credentialStore.has("deepseek");
  const rows = builtinCatalog.map((item) =>
    item.kind === "deepseek" ? { ...item, available: deepseekOn } : { ...item },
  );
  for (const item of customProviders) {
    rows.push({
      id: item.id,
      display_name: item.display_name,
      kind: "openai_compat",
      available: credentialStore.has(item.id),
      model: item.model,
    });
  }
  return rows;
}

function credentialSlots() {
  const ids = new Set(["deepseek", ...credentialStore.keys(), ...customProviders.map((item) => item.id)]);
  return [...ids].sort().map((id) => {
    const secret = credentialStore.get(id);
    return { id, present: Boolean(secret), fingerprint: secret ? fingerprint(secret) : "" };
  });
}

function envelope(result, requestId) {
  return { ok: true, request_id: requestId, result };
}

function fail(code, message, requestId, type = "Error") {
  return { ok: false, request_id: requestId, error: { type, code, message } };
}

const MOCK_OUTPUTS = join(REPO_ROOT, "outputs");
const PROJECTS = {
  outputs_dir: MOCK_OUTPUTS,
  projects: [
    {
      project_id: "example-structure",
      title: "Example structure",
      disciplines: ["structure"],
      sheet_count: 16,
      working_set_count: 47,
      preview_png_count: 6,
      has_presenter_view: false,
      has_building_model: false,
      readonly_root: join(MOCK_OUTPUTS, "example-structure"),
    },
    {
      project_id: "example-architecture",
      title: "Example architecture",
      disciplines: ["architecture"],
      sheet_count: 13,
      working_set_count: 0,
      preview_png_count: 2,
      has_presenter_view: true,
      has_building_model: false,
      readonly_root: join(MOCK_OUTPUTS, "example-architecture"),
    },
  ],
};

function sheet(drawingId, title, extras = {}) {
  return {
    drawing_id: drawingId,
    sheet_ref: `sheet:mock:${drawingId}`,
    title,
    entity_count: extras.entity_count ?? 1200,
    scale_factor: 100.0,
    has_sheet_png: extras.has_sheet_png ?? true,
    working_set_count: extras.working_set_count ?? 3,
    default_kind: extras.default_kind ?? "working_set",
    default_region_id: extras.default_region_id ?? "主体1",
  };
}

const SHEETS = {
  "example-structure": [
    sheet("B01", "地下室梁配筋图"),
    sheet("B02", "基础梁配筋图"),
    sheet("B03", "屋面梁配筋图", { entity_count: 5452, working_set_count: 7 }),
    sheet("S01", "楼梯详图", { default_kind: "sheet", default_region_id: null, working_set_count: 0 }),
    sheet("W01", "墙身详图"),
  ],
  "example-architecture": [
    sheet("P02", "二层平面图", { default_kind: "sheet", default_region_id: null, working_set_count: 0 }),
    sheet("P03", "三层平面图", { default_kind: "sheet", default_region_id: null, working_set_count: 0 }),
  ],
};

const INBOX = {
  "example-structure": [
    {
      entry_id: "inbox:dwg:b03roof00000001",
      stored_name: "B03-roof.dwg",
      category: "dwg",
      bytes: 245760,
      received_at: "2026-08-20T02:00:00Z",
      kind: "dwg",
      title: "屋面梁配筋",
      status: "compile_required",
      media_type: "application/acad",
    },
    {
      entry_id: "inbox:reference:designnotes01",
      stored_name: "design-notes.docx",
      category: "reference",
      bytes: 18432,
      received_at: "2026-08-20T03:00:00Z",
      kind: "reference",
      title: "设计说明",
      status: "registered",
      media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    },
    {
      entry_id: "inbox:reference:reviewminutes1",
      stored_name: "review-minutes.txt",
      category: "reference",
      bytes: 2048,
      received_at: "2026-08-20T04:00:00Z",
      kind: "reference",
      title: "会审纪要",
      status: "registered",
      media_type: "text/plain",
    },
  ],
};

const PLAN_DOCS = {
  "example-structure": [
    {
      inbox_entry_id: "inbox:reference:y7-formwork-plan",
      title: "常熟农副产品交易城",
      stored_name: "Y-7.docx",
      original_name: "Y-7楼模板及支撑体系专项施工方案.docx",
      media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      parse_status: "ready",
      section_count: 3,
      param_count: 6,
      fact_ref: "ground:plan_doc:y7-formwork-plan",
    },
  ],
};

const PLAN_SECTIONS = {
  "inbox:reference:y7-formwork-plan": [
    { path: "4 模板", title: "模板", level: 1, parent_path: null, param_count: 3, fact_ref: "ground:plan_section:tmpl" },
    { path: "4.2 板厚", title: "板厚", level: 2, parent_path: "4 模板", param_count: 2, fact_ref: "ground:plan_section:slab" },
    { path: "5 支撑", title: "支撑", level: 1, parent_path: null, param_count: 1, fact_ref: "ground:plan_section:prop" },
  ],
};

const PLAN_FINDINGS = {
  "inbox:reference:y7-formwork-plan": [
    {
      finding_id: "find-lb2-slab",
      status: "deviation",
      member_id_norm: "LB2",
      param_type: "slab_thickness",
      plan_value: { raw: "h=100", norm: 100, unit: "mm" },
      drawing_value: { raw: "h=120", norm: 120, unit: "mm" },
      severity: "P0",
      verdict: "plan_issue",
      weaker_side: "plan",
      align: {
        complete: true,
        storey_id: "二层",
        axis_ref: "A-B",
        member_id_norm: "LB2",
        param_type: "slab_thickness",
      },
      locate: { drawing_id: "B03", highlight_query: "LB2" },
      plan_ref: { section_path: "4.2 板厚", quote: "LB2 h=100" },
      ground_ref: { drawing_id: "B03", fact_kind: "drawing_param" },
      warnings: [],
    },
    {
      finding_id: "find-kl1-section",
      status: "consistent",
      member_id_norm: "KL1",
      param_type: "section_mm",
      plan_value: { raw: "300×750", norm: [300, 750], unit: "mm" },
      drawing_value: { raw: "300×750", norm: [300, 750], unit: "mm" },
      severity: "P2",
      verdict: "aligned",
      weaker_side: "none",
      align: {
        complete: true,
        storey_id: "二层",
        axis_ref: "A-C",
        member_id_norm: "KL1",
        param_type: "section_mm",
      },
      locate: { drawing_id: "B03", highlight_query: "KL1" },
      plan_ref: { section_path: "4 模板", quote: "KL1、KL3、KL7 300×750" },
      warnings: [],
    },
    {
      finding_id: "find-lb1-slab",
      status: "deviation",
      member_id_norm: "LB1",
      param_type: "slab_thickness",
      plan_value: { raw: "h=110", norm: 110, unit: "mm" },
      drawing_value: { raw: "h=120", norm: 120, unit: "mm" },
      severity: "P1",
      verdict: "plan_issue",
      weaker_side: "plan",
      align: {
        complete: true,
        storey_id: "一层",
        axis_ref: "C-D",
        member_id_norm: "LB1",
        param_type: "slab_thickness",
      },
      locate: { drawing_id: "B03", highlight_query: "LB1" },
      plan_ref: { section_path: "4.2 板厚", quote: "LB1/LB3 h=110" },
      warnings: [],
    },
    {
      finding_id: "find-prop-space",
      status: "missing_in_drawing",
      member_id_norm: "LB2",
      param_type: "prop_spacing",
      plan_value: { raw: "1.2×1.2 m", norm: 1200, unit: "mm" },
      drawing_value: null,
      severity: "insufficient",
      verdict: "insufficient",
      weaker_side: "none",
      align: {
        complete: false,
        storey_id: "二层",
        axis_ref: null,
        member_id_norm: "LB2",
        param_type: "prop_spacing",
      },
      locate: { drawing_id: "B03", highlight_query: "LB2" },
      plan_ref: { section_path: "5 支撑", quote: "立杆间距 1.2×1.2 m" },
      warnings: ["storey_unspecified"],
    },
    {
      finding_id: "find-kl3-missing-plan",
      status: "missing_in_plan",
      member_id_norm: "KL3",
      param_type: "concrete_grade",
      plan_value: null,
      drawing_value: { raw: "C30", norm: "C30", unit: null },
      severity: "P0",
      verdict: "plan_issue",
      weaker_side: "plan",
      align: {
        complete: true,
        storey_id: "二层",
        axis_ref: "B-C",
        member_id_norm: "KL3",
        param_type: "concrete_grade",
      },
      locate: { drawing_id: "B03", highlight_query: "KL3" },
      plan_ref: { section_path: "4 模板", quote: null },
      warnings: [],
    },
    {
      finding_id: "find-mark-p2",
      status: "deviation",
      member_id_norm: "KL1",
      param_type: "member_mark",
      plan_value: { raw: "KL1", norm: "KL1" },
      drawing_value: { raw: "KL1A", norm: "KL1A" },
      severity: "P2",
      verdict: "drawing_stronger",
      weaker_side: "drawing",
      align: {
        complete: true,
        storey_id: "二层",
        axis_ref: "A-C",
        member_id_norm: "KL1",
        param_type: "member_mark",
      },
      locate: { drawing_id: "B03", highlight_query: "KL1" },
      plan_ref: { section_path: "4 模板", quote: "KL1" },
      warnings: [],
    },
  ],
};

const REGIONS = {
  "example-structure:B03": [
    {
      region_id: "主体1",
      label: "主体-1",
      geometry_relpath: "components/sheet_regions/B03-主体1-geometry.json",
      in_count: 480,
    },
    {
      region_id: "详图2",
      label: "详图-2",
      geometry_relpath: "components/sheet_regions/B03-详图2-geometry.json",
      in_count: 96,
    },
  ],
};

const SKILLS = [
  {
    skill_id: "constitution.grounded",
    version: "1.0.0",
    layer: "constitution",
    title: "Grounded constitution",
    applies_to: { disciplines: ["structure", "architecture"], object_types: [] },
  },
  {
    skill_id: "discipline.structure",
    version: "1.0.0",
    layer: "discipline",
    title: "Structure discipline",
    applies_to: { disciplines: ["structure"], object_types: ["axis"] },
  },
  {
    skill_id: "drawing.structure_plan",
    version: "1.0.0",
    layer: "drawing",
    title: "Structure plan",
    applies_to: { disciplines: ["structure"], object_types: ["axis"] },
  },
  {
    skill_id: "task.axis_analysis",
    version: "1.0.0",
    layer: "task",
    title: "Axis grid analysis",
    applies_to: { disciplines: ["structure"], object_types: ["axis"] },
  },
  {
    skill_id: "task.architecture_opening",
    version: "1.0.0",
    layer: "task",
    title: "Architectural opening composition",
    applies_to: { disciplines: ["architecture"], object_types: ["Opening", "Door", "Window"] },
  },
  {
    skill_id: "task.qa_cite_only",
    version: "1.0.0",
    layer: "task",
    title: "Evidence-cited question answering",
    applies_to: { disciplines: ["structure"], object_types: [] },
  },
  {
    skill_id: "task.display_pilot",
    version: "1.0.0",
    layer: "task",
    title: "Display pilot",
    applies_to: { projects: ["*"] },
  },
];

const PLAYBOOKS = {
  playbooks: [
    {
      id: "axis_grid_pipeline",
      version: "1.0.0",
      title: "Axis grid to canonical axis",
      default_skill_ids: ["constitution.grounded", "task.deterministic_axis_grid"],
    },
    {
      id: "intake_pipeline",
      version: "1.0.0",
      title: "Compiler intake to project digest",
      default_skill_ids: ["constitution.grounded", "task.deterministic_intake"],
    },
  ],
};

const CATEGORIES = [
  "ground_query",
  "deterministic_extract",
  "deterministic_compute",
  "workspace",
  "governance",
  "view",
];

function capabilities() {
  const items = [];
  for (let i = 0; i < 50; i += 1) {
    items.push({
      id: i === 0 ? "ground.search_text" : `mock.capability_${String(i).padStart(2, "0")}`,
      version: "1.0.0",
      category: CATEGORIES[i % CATEGORIES.length],
      read_only: true,
      deterministic: i !== 0,
      risk: "low",
      purpose: "dev-only mock capability",
      enabled: i < 7,
    });
  }
  for (const id of [
    "ui.state.get",
    "ui.catalog.sheets",
    "ui.catalog.regions",
    "ui.show_sheet",
    "view.sheet.render",
    "extract.sheet_census",
    "view.render.scene",
  ]) {
    items.push({
      id,
      version: "1.0.0",
      category: id.startsWith("extract.") ? "deterministic_extract" : "view",
      read_only: id !== "ui.show_sheet" && id !== "view.sheet.render",
      deterministic: true,
      risk: "low",
      purpose: "dev-only display capability",
      enabled: true,
    });
  }
  return items;
}

const sessions = new Map();
const uiStates = new Map();
const uiCommands = new Map();
const uiSubscribers = [];

function nowIso() {
  return new Date().toISOString();
}

function planToolEnvelope(capabilityId, summary, data, extras = {}) {
  return {
    ok: true,
    status: extras.status || "ok",
    capability_id: capabilityId,
    summary,
    data,
    counts: extras.counts,
    warnings: extras.warnings || [],
    error: extras.error || null,
  };
}

function pngBoxToWorld(x0, y0, x1, y1) {
  const [ax, ay] = pngToWorld(x0, y0);
  const [bx, by] = pngToWorld(x1, y1);
  return [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)];
}

const Y7_PLAN = {
  inbox_entry_id: "inbox:reference:y7-formwork-plan",
  plan_title: "Y-7楼模板及支撑体系专项施工方案",
};

// Review findings as GET review/findings serves them (spec §5). B03's full
// sheet is aligned; S01 is not, so its marks fall back to the hint.
const REVIEW_FINDINGS = {
  "example-structure": [
    {
      finding_id: "rf-mock-kl1-prop",
      label: "KL1 梁底支撑",
      title: "方案未写 KL1 梁底支撑立杆间距",
      severity: "critical",
      category: "missing_in_plan",
      reason: "B03 中 KL1 跨度较大，图纸要求梁底加密支撑；方案第 5 节只写了板底立杆间距。",
      suggestion: "补充 KL1 梁底立杆纵横间距和水平杆步距。",
      plan_quote: "立杆纵横间距不大于 900mm",
      plan_section: "5 支撑",
      ...Y7_PLAN,
      recorded_at: "2026-11-10T02:10:00Z",
      status: "open",
      evidence: [
        {
          drawing_id: "B03",
          drawing_title: "屋面梁配筋图",
          handles: ["KL1", "BEAM0"],
          note: "KL1 及其所在梁线",
          boxes: [pngBoxToWorld(345, 130, 375, 150), pngBoxToWorld(80, 137, 780, 143)],
        },
      ],
    },
    {
      finding_id: "rf-mock-lb2-thick",
      label: "LB2 板厚",
      title: "方案写 LB2 板厚 100mm，图纸为 120mm",
      severity: "high",
      category: "drawing_conflict",
      reason: "B03 标注 LB2 h=120；方案 4.2 节写 h=100。",
      suggestion: "按图纸改为 120mm，或附设计变更依据。",
      plan_quote: "楼板厚度 h=100mm",
      plan_section: "4.2 板厚",
      ...Y7_PLAN,
      recorded_at: "2026-11-10T02:00:00Z",
      status: "open",
      evidence: [
        { drawing_id: "B03", drawing_title: "屋面梁配筋图", handles: ["LB2"], note: "LB2 h=120", boxes: [pngBoxToWorld(205, 190, 235, 210)] },
      ],
    },
    {
      finding_id: "rf-mock-lb1-scope",
      label: "LB1 适用范围",
      title: "方案把 LB1 做法套用到楼梯间，图纸楼梯板另有详图",
      severity: "medium",
      category: "scope_mismatch",
      reason: "方案 4 节写“各层楼板统一按 LB1 做法”，S01 楼梯板有独立配筋详图。",
      suggestion: "楼梯板单独说明，引用 S01 详图。",
      plan_quote: "各层楼板统一按 LB1 做法施工",
      plan_section: "4 模板",
      ...Y7_PLAN,
      recorded_at: "2026-11-10T01:50:00Z",
      status: "open",
      evidence: [
        { drawing_id: "B03", drawing_title: "屋面梁配筋图", handles: ["LB1"], note: null, boxes: [pngBoxToWorld(488, 250, 512, 270)] },
        { drawing_id: "S01", drawing_title: "楼梯详图", handles: ["T1"], note: "楼梯板详图", boxes: [pngBoxToWorld(600, 380, 700, 420)] },
      ],
    },
    {
      finding_id: "rf-mock-stair-note",
      label: "楼梯说明",
      title: "楼梯详图说明与方案表述可能不一致，需人工确认",
      severity: "low",
      category: "needs_confirmation",
      reason: "说明文字被图框遮挡，无法确认是否要求先浇平台梁。",
      suggestion: "请设计确认施工顺序。",
      plan_quote: null,
      plan_section: null,
      ...Y7_PLAN,
      recorded_at: "2026-11-10T01:40:00Z",
      status: "open",
      evidence: [
        { drawing_id: "S01", drawing_title: "楼梯详图", handles: ["N1"], note: null, boxes: [pngBoxToWorld(120, 460, 300, 480)] },
      ],
    },
    {
      finding_id: "rf-mock-plan-internal",
      label: "混凝土等级",
      title: "方案前后混凝土等级不一致（C30 / C35）",
      severity: "medium",
      category: "plan_internal",
      reason: "4 节写 C30，5 节写 C35。",
      suggestion: "统一为图纸要求的等级。",
      plan_quote: "混凝土强度等级 C30",
      plan_section: "4 模板",
      ...Y7_PLAN,
      recorded_at: "2026-11-10T01:30:00Z",
      status: "open",
      evidence: [],
    },
  ],
};

function reviewFindingRows(projectId, drawingId, status = "open") {
  const rows = (REVIEW_FINDINGS[projectId] ?? []).filter((row) => row.status === status);
  if (!drawingId) return rows.map((row) => ({ ...row, boxes: row.evidence.flatMap((item) => item.boxes) }));
  return rows.flatMap((row) => {
    const evidence = row.evidence.filter((item) => item.drawing_id === drawingId);
    return evidence.length ? [{ ...row, evidence, boxes: evidence.flatMap((item) => item.boxes) }] : [];
  });
}

function paddedUnion(boxes, ratio = 0.6) {
  if (!boxes.length) return null;
  const xmin = Math.min(...boxes.map((box) => box[0]));
  const ymin = Math.min(...boxes.map((box) => box[1]));
  const xmax = Math.max(...boxes.map((box) => box[2]));
  const ymax = Math.max(...boxes.map((box) => box[3]));
  const pad = Math.max(xmax - xmin, ymax - ymin, MOCK_PAD * 20) * ratio;
  return [xmin - pad, ymin - pad, xmax + pad, ymax + pad];
}

/**
 * The real ui.reveal_findings tool resolves items server-side; a hand-posted
 * command may carry only drawing_id / finding_ids, so fill the rest here.
 */
function completeRevealCommand(projectId, command) {
  if (command.action !== "reveal_findings" || Array.isArray(command.items)) return command;
  const wanted = Array.isArray(command.finding_ids) ? new Set(command.finding_ids) : null;
  const firstWanted = wanted ? reviewFindingRows(projectId, null).find((row) => wanted.has(row.finding_id)) : null;
  const drawingId = command.drawing_id || firstWanted?.evidence[0]?.drawing_id || "B03";
  const items = reviewFindingRows(projectId, drawingId)
    .filter((row) => !wanted || wanted.has(row.finding_id))
    .map(({ finding_id, label, title, severity, category, reason, suggestion, plan_quote, plan_section, plan_title, boxes }) => ({
      finding_id, label, title, severity, category, reason, suggestion, plan_quote, plan_section, plan_title, boxes,
    }));
  const focusId = command.focus_finding_id || items[0]?.finding_id || null;
  const focusItem = items.find((item) => item.finding_id === focusId);
  return {
    project_id: projectId,
    resolved_title: (SHEETS[projectId] ?? []).find((item) => item.drawing_id === drawingId)?.title ?? null,
    region_id: null,
    render_kind: "sheet",
    overlay_mode: "replace",
    ...command,
    drawing_id: drawingId,
    items,
    focus_finding_id: focusId,
    focus_bbox: command.focus_bbox ?? paddedUnion(focusItem?.boxes ?? []),
  };
}

const PLAN_UPLOADS = new Map();
const PLAN_INTAKE_MS = 4000;

function uploadIntakeStatus(upload) {
  if (Date.now() - upload.received_ms < PLAN_INTAKE_MS) return "pending";
  return /fail|失败/i.test(upload.original_name) ? "failed" : "ingested";
}

function settleUploadIntake(projectId, upload) {
  if (upload.settled || uploadIntakeStatus(upload) !== "ingested") return;
  upload.settled = true;
  const docs = PLAN_DOCS[projectId] ?? (PLAN_DOCS[projectId] = []);
  docs.push({
    inbox_entry_id: upload.entry_id,
    title: upload.original_name.replace(/\.docx$/i, ""),
    stored_name: upload.stored_name,
    original_name: upload.original_name,
    media_type: upload.media_type,
    parse_status: "ready",
    section_count: 2,
    param_count: 0,
    fact_ref: `ground:plan_doc:${upload.entry_id.split(":").pop()}`,
  });
  PLAN_SECTIONS[upload.entry_id] = [
    { path: "1 工程概况", title: "工程概况", level: 1, parent_path: null, param_count: 0, fact_ref: null },
    { path: "2 施工部署", title: "施工部署", level: 1, parent_path: null, param_count: 0, fact_ref: null },
  ];
}

function projectDocuments(projectId) {
  const uploads = PLAN_UPLOADS.get(projectId) ?? [];
  for (const upload of uploads) settleUploadIntake(projectId, upload);
  const uploadedIds = new Set(uploads.map((upload) => upload.entry_id));
  const plans = [
    ...(PLAN_DOCS[projectId] ?? [])
      .filter((doc) => !uploadedIds.has(doc.inbox_entry_id))
      .map((doc) => ({
        inbox_entry_id: doc.inbox_entry_id,
        original_name: doc.original_name,
        stored_name: doc.stored_name,
        title: doc.title,
        media_type: doc.media_type,
        intake_status: "ingested",
        intake_error: null,
        section_count: doc.section_count,
        fact_ref: doc.fact_ref,
      })),
    ...uploads.map((upload) => {
      const status = uploadIntakeStatus(upload);
      return {
        inbox_entry_id: upload.entry_id,
        original_name: upload.original_name,
        stored_name: upload.stored_name,
        title: null,
        sha256: upload.sha256,
        bytes: upload.bytes,
        received_at: upload.received_at,
        media_type: upload.media_type,
        intake_status: status,
        intake_error: status === "failed" ? "mock: 文件名含 fail，模拟入库失败" : null,
        section_count: status === "ingested" ? 2 : null,
        fact_ref: null,
      };
    }),
  ];
  return {
    plans,
    drawing_set: { sheet_count: (SHEETS[projectId] ?? []).length, hint: null },
    counts: { plans: plans.length, ingested: plans.filter((plan) => plan.intake_status === "ingested").length },
  };
}

/** Just enough multipart parsing for one `file` part: its filename and bytes. */
function parseMultipartFile(req, raw) {
  const boundary = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(req.headers["content-type"] || "");
  const marker = boundary ? `--${boundary[1] || boundary[2]}` : null;
  if (!marker) return null;
  const text = raw.toString("latin1");
  for (const part of text.split(marker)) {
    const split = part.indexOf("\r\n\r\n");
    if (split < 0) continue;
    const head = part.slice(0, split);
    if (!/;\s*name="(file|inbox)"/i.test(head)) continue;
    const name = /filename="([^"]*)"/i.exec(head)?.[1] ?? "upload.bin";
    const body = Buffer.from(part.slice(split + 4).replace(/\r\n$/, ""), "latin1");
    return { filename: Buffer.from(name, "latin1").toString("utf8"), body };
  }
  return null;
}

function readRawBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

function broadcastDisplayCommand(projectId, command) {
  uiCommands.set(command.request_id, { ...command, status: "accepted", project_id: projectId });
  for (const sub of uiSubscribers.filter((item) => item.projectId === projectId)) {
    try {
      sub.res.write(`event: display_command\ndata: ${JSON.stringify(command)}\n\n`);
    } catch {
      /* closed */
    }
  }
}

function summarizeFindings(findings) {
  const counts = {
    consistent: 0,
    deviation: 0,
    missing_in_drawing: 0,
    missing_in_plan: 0,
    p0: 0,
    p1: 0,
    p2: 0,
    insufficient: 0,
  };
  for (const finding of findings) {
    if (finding.status in counts) counts[finding.status] += 1;
    if (finding.severity === "P0") counts.p0 += 1;
    else if (finding.severity === "P1") counts.p1 += 1;
    else if (finding.severity === "P2") counts.p2 += 1;
    else if (finding.severity === "insufficient") counts.insufficient += 1;
  }
  return counts;
}

function makeEvent(session, sequence, eventType, payload, turnId = "turn-1") {
  return {
    event_id: `evt-${sequence}`,
    session_id: session.session_id,
    sequence,
    turn_id: turnId,
    step_id: `step-${sequence}`,
    event_type: eventType,
    timestamp: nowIso(),
    payload,
    previous_event_hash: sequence === 1 ? "" : `hash-${sequence - 1}`,
    event_hash: `hash-${sequence}`,
  };
}

function finishTurn(session, text) {
  const turnId = session.turn_id;
  const connected = uiSubscribers.some((item) => item.projectId === session.project_id);
  const requestId = `display:${session.session_id}:${turnId}:demo-show-1`;
  const showStatus = connected ? "accepted" : "blocked";
  const showReason = connected ? null : "frontend_not_connected";
  const command = {
    action: "show_sheet",
    request_id: requestId,
    session_ref: session.session_id,
    turn_id: turnId,
    call_id: "demo-show-1",
    project_id: session.project_id,
    drawing_id: "B03",
    region_id: null,
    view_mode: "2d",
    render_kind: "sheet",
    artifact_ref: null,
    fit: true,
    resolved_title: "屋面梁配筋图",
  };
  session.events.push(
    makeEvent(
      session,
      session.events.length + 1,
      "tool_call",
      { tool_call: { call_id: "demo-search-1", tool_name: "ground.search_text", arguments: { text: "KL", limit: 8 } }, attempt: 1 },
      turnId,
    ),
  );
  session.chat_items = [
    { kind: "user", turn_id: turnId, text },
    {
      kind: "tool_card",
      turn_id: turnId,
      call_id: "demo-search-1",
      capability_id: "ground.search_text",
      status: "running",
      emitted_refs: [],
      ledger_badge: null,
      sequence: session.events.length,
    },
  ];
  setTimeout(() => {
    session.events.push(
      makeEvent(
        session,
        session.events.length + 1,
        "tool_result",
        { tool_result: { call_id: "demo-search-1", tool_name: "ground.search_text", ok: true, output: { emitted_fact_refs: [] } } },
        turnId,
      ),
    );
    session.events.push(
      makeEvent(
        session,
        session.events.length + 1,
        "tool_call",
        { tool_call: { call_id: "demo-catalog-sheets-1", tool_name: "ui.catalog.sheets", arguments: {} }, attempt: 1 },
        turnId,
      ),
    );
    session.events.push(
      makeEvent(
        session,
        session.events.length + 1,
        "tool_result",
        {
          tool_result: {
            call_id: "demo-catalog-sheets-1",
            tool_name: "ui.catalog.sheets",
            ok: true,
            output: {
              result: {
                status: "ok",
                sheets: (SHEETS[session.project_id] ?? []).map((item) => ({
                  drawing_id: item.drawing_id,
                  title: item.title,
                  entity_count: item.entity_count,
                  default_kind: item.default_kind,
                  default_region_id: item.default_region_id,
                  has_sheet_png: item.has_sheet_png,
                  working_set_count: item.working_set_count,
                })),
              },
            },
          },
        },
        turnId,
      ),
    );
    session.events.push(
      makeEvent(
        session,
        session.events.length + 1,
        "tool_call",
        { tool_call: { call_id: "demo-show-1", tool_name: "ui.show_sheet", arguments: { drawing_id: "B03", view_mode: "2d", render_kind: "sheet" } }, attempt: 1 },
        turnId,
      ),
    );
    session.events.push(
      makeEvent(
        session,
        session.events.length + 1,
        "tool_result",
        {
          tool_result: {
            call_id: "demo-show-1",
            tool_name: "ui.show_sheet",
            ok: true,
            output: {
              result: {
                status: showStatus,
                reason_code: showReason,
                request_id: requestId,
                opened_refs: ["drawing:B03"],
                command: connected ? command : null,
              },
            },
          },
        },
        turnId,
      ),
    );
    if (connected) {
      uiCommands.set(requestId, { ...command, status: "accepted", project_id: session.project_id });
      for (const sub of uiSubscribers.filter((item) => item.projectId === session.project_id)) {
        try {
          sub.res.write(`event: display_command\ndata: ${JSON.stringify(command)}\n\n`);
        } catch {
          /* closed */
        }
      }
    }
    session.events.push(
      makeEvent(session, session.events.length + 1, "answer", {
        answer: "脚本演示：已调用 ground.search_text，并请求打开 B03 整页。",
      }, turnId),
    );
    const noticeText = connected
      ? "已为你打开 B03 屋面梁配筋图"
      : "未能打开 B03…（frontend_not_connected）";
    session.chat_items = [
      { kind: "user", turn_id: turnId, text },
      {
        kind: "tool_card",
        turn_id: turnId,
        call_id: "demo-search-1",
        capability_id: "ground.search_text",
        status: "ok",
        emitted_refs: [],
        ledger_badge: null,
        sequence: 2,
      },
      {
        kind: "tool_card",
        turn_id: turnId,
        call_id: "demo-show-1",
        capability_id: "ui.show_sheet",
        status: "ok",
        emitted_refs: ["drawing:B03"],
        ledger_badge: null,
        sequence: 6,
      },
      {
        kind: "display_notice",
        turn_id: turnId,
        call_id: "demo-show-1",
        request_id: requestId,
        text: noticeText,
        sequence: 6,
      },
      {
        kind: "assistant",
        turn_id: turnId,
        text: "脚本演示：已调用 ground.search_text，并请求打开 B03 整页。未导入 Ground 时闭集为空，保持 unknown。",
        citations: [],
        stop_reason: "completed",
      },
    ];
    session.status = "completed";
    session.stop_reason = "completed";
  }, 350);
}

function finishPlaybook(session) {
  session.chat_items = [
    {
      kind: "tool_card",
      turn_id: "turn-1",
      call_id: "demo-axis-1",
      capability_id: "ground.search_text",
      status: "running",
      emitted_refs: [],
      ledger_badge: null,
      sequence: 1,
    },
  ];
  session.events.push(
    makeEvent(session, 1, "tool_call", {
      tool_call: { call_id: "demo-axis-1", tool_name: "ground.search_text", arguments: { text: "1" } },
    }),
  );
  setTimeout(() => {
    session.events.push(makeEvent(session, 2, "tool_result", { call_id: "demo-axis-1", ok: true, output: {} }));
    session.chat_items = [
      {
        kind: "tool_card",
        turn_id: "turn-1",
        call_id: "demo-axis-1",
        capability_id: "ground.search_text",
        status: "ok",
        emitted_refs: [],
        ledger_badge: null,
        sequence: 2,
      },
      {
        kind: "assistant",
        turn_id: "turn-1",
        text: "无 Ground，evidence_insufficient。",
        citations: [],
        stop_reason: "evidence_insufficient",
      },
    ];
    session.status = "completed";
    session.stop_reason = "evidence_insufficient";
  }, 350);
}

function cors(req, res) {
  const origin = req.headers.origin;
  if (!origin) return;
  try {
    const url = new URL(origin);
    if (url.hostname === "127.0.0.1" || url.hostname === "localhost") {
      res.setHeader("Access-Control-Allow-Origin", origin);
      res.setHeader("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS");
      res.setHeader("Access-Control-Allow-Headers", "Content-Type, X-Request-Id");
    }
  } catch {
    /* ignore */
  }
}

function sendJson(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
  res.end(data);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      if (chunks.length === 0) return resolve({});
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
      } catch (error) {
        reject(error);
      }
    });
    req.on("error", reject);
  });
}

async function handle(req, res, port) {
  cors(req, res);
  if (req.method === "OPTIONS") {
    res.writeHead(204);
    res.end();
    return;
  }
  const requestId = req.headers["x-request-id"] || randomUUID();
  const url = new URL(req.url ?? "/", `http://${HOST}:${port}`);
  const path = decodeURIComponent(url.pathname);

  if (req.method === "GET" && path === "/health") {
    sendJson(
      res,
      200,
      envelope(
        {
          service: "cdm-ir-desktop-bridge",
          version: "1.4.0",
          python: "mock",
          bind: `${HOST}:${port}`,
          outputs_dir: PROJECTS.outputs_dir,
          runtime_dir: join(REPO_ROOT, ".runtime"),
          matplotlib: true,
          display_subscribers: uiSubscribers.length,
          providers: Object.fromEntries(catalogProviders().map((item) => [item.id, item.available])),
        },
        requestId,
      ),
    );
    return;
  }

  if (req.method === "GET" && path === "/api/v1/providers") {
    sendJson(res, 200, envelope({ providers: catalogProviders() }, requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/settings/credentials") {
    sendJson(res, 200, envelope({ slots: credentialSlots() }, requestId));
    return;
  }

  if (req.method === "POST" && path === "/api/v1/settings/credentials") {
    const body = await readBody(req);
    const slot = String(body.slot || "").trim().toLowerCase();
    const apiKey = String(body.api_key || "").trim();
    if (!/^[a-z][a-z0-9-]{1,31}$/.test(slot) || !apiKey) {
      sendJson(res, 400, fail("bad_request", "slot and api_key are required", requestId));
      return;
    }
    credentialStore.set(slot, apiKey);
    sendJson(res, 200, envelope({ slot, saved: true, fingerprint: fingerprint(apiKey) }, requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/settings/providers") {
    sendJson(
      res,
      200,
      envelope({ schema_version: "1.0.0", providers: customProviders.map(publicCustom) }, requestId),
    );
    return;
  }

  if ((req.method === "POST" || req.method === "PUT") && path === "/api/v1/settings/providers") {
    const body = await readBody(req);
    const id = String(body.id || "").trim().toLowerCase();
    if (!/^[a-z][a-z0-9-]{1,31}$/.test(id) || !body.base_url) {
      sendJson(res, 400, fail("bad_request", "id and base_url are required", requestId));
      return;
    }
    if (["scripted", "cursor-cli", "codex-cli", "live", "deterministic"].includes(id) || id.startsWith("deepseek-")) {
      sendJson(res, 400, fail("bad_request", `provider id collides with builtin: ${id}`, requestId));
      return;
    }
    const apiKey = String(body.api_key || "").trim();
    if (apiKey) credentialStore.set(id, apiKey);
    const record = {
      id,
      display_name: String(body.display_name || id),
      base_url: String(body.base_url).replace(/\/$/, ""),
      model: String(body.model || id),
      timeout_seconds: Number(body.timeout_seconds || 180),
      api_key_ref: `file:${id}`,
      kind: "openai_compat",
    };
    const index = customProviders.findIndex((item) => item.id === id);
    if (index >= 0) customProviders[index] = record;
    else customProviders.push(record);
    sendJson(res, 200, envelope(publicCustom(record), requestId));
    return;
  }

  const deleteMatch = path.match(/^\/api\/v1\/settings\/providers\/([^/]+)$/);
  if (req.method === "DELETE" && deleteMatch) {
    const id = decodeURIComponent(deleteMatch[1]);
    const index = customProviders.findIndex((item) => item.id === id);
    if (index < 0) {
      sendJson(res, 404, fail("not_found", `unknown provider: ${id}`, requestId));
      return;
    }
    customProviders.splice(index, 1);
    sendJson(res, 200, envelope({ id, deleted: true }, requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/projects") {
    sendJson(res, 200, envelope(PROJECTS, requestId));
    return;
  }

  let m = path.match(/^\/api\/v1\/projects\/([^/]+)\/plans$/);
  if (req.method === "GET" && m) {
    const documents = PLAN_DOCS[m[1]] ?? [];
    sendJson(
      res,
      200,
      envelope(
        planToolEnvelope(
          "plan.list",
          documents.length ? `已列出 ${documents.length} 份方案` : "方案文档库为空",
          { documents },
          { counts: { documents: documents.length, params: documents.reduce((sum, item) => sum + (item.param_count || 0), 0) } },
        ),
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/plans\/([^/]+)\/sections$/);
  if (req.method === "GET" && m) {
    const sections = PLAN_SECTIONS[decodeURIComponent(m[2])] ?? [];
    sendJson(
      res,
      200,
      envelope(
        planToolEnvelope("plan.sections", sections.length ? `已列出 ${sections.length} 节` : "该方案没有章节", { sections }),
        requestId,
      ),
    );
    return;
  }

  if (req.method === "POST" && path.match(/^\/api\/v1\/projects\/[^/]+\/plans\/search$/)) {
    sendJson(
      res,
      200,
      envelope(planToolEnvelope("plan.search", "未命中", { hits: [] }, { status: "empty" }), requestId),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/plans\/cross_check$/);
  if (req.method === "POST" && m) {
    const body = await readBody(req);
    const entryId = body.inbox_entry_id || "inbox:reference:y7-formwork-plan";
    const findings = PLAN_FINDINGS[entryId] ?? [];
    const summary_counts = summarizeFindings(findings);
    sendJson(
      res,
      200,
      envelope(
        planToolEnvelope(
          "plan.cross_check",
          `已对照列出 ${findings.length} 条（P0 ${summary_counts.p0}）。以图纸为准，待人确认。`,
          { findings, summary_counts },
        ),
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/inbox$/);
  if (req.method === "GET" && m) {
    sendJson(res, 200, envelope({ project_id: m[1], entries: INBOX[m[1]] ?? [] }, requestId));
    return;
  }
  if (req.method === "POST" && m) {
    const projectId = m[1];
    const file = parseMultipartFile(req, await readRawBody(req));
    if (!file) {
      sendJson(res, 400, fail("bad_request", "multipart field `file` is required", requestId, "BridgeError"));
      return;
    }
    if (!/\.(docx|pdf|txt|md)$/i.test(file.filename)) {
      sendJson(res, 500, fail("internal", `unsupported inbox file suffix: ${file.filename}`, requestId, "ValueError"));
      return;
    }
    const sha256 = createHash("sha256").update(file.body).digest("hex");
    const suffix = file.filename.slice(file.filename.lastIndexOf(".")).toLowerCase();
    const record = {
      schema_version: "1.0.0",
      entry_id: `inbox:reference:${sha256.slice(0, 16)}`,
      kind: "reference",
      filename: `${sha256.slice(0, 16)}${suffix}`,
      stored_name: `${sha256.slice(0, 16)}${suffix}`,
      sha256,
      bytes: file.body.length,
      received_at: nowIso(),
      status: "registered",
      original_name: file.filename,
      media_type: suffix === ".docx"
        ? "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        : "application/octet-stream",
      title: null,
      notes: null,
    };
    (INBOX[projectId] ?? (INBOX[projectId] = [])).push({ ...record, category: "reference" });
    if (suffix === ".docx" || suffix === ".pdf") {
      const uploads = PLAN_UPLOADS.get(projectId) ?? [];
      uploads.push({ ...record, received_ms: Date.now(), settled: false });
      PLAN_UPLOADS.set(projectId, uploads);
    }
    sendJson(res, 200, envelope(record, requestId));
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/documents$/);
  if (req.method === "GET" && m) {
    sendJson(res, 200, envelope(projectDocuments(m[1]), requestId));
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/review\/findings$/);
  if (req.method === "GET" && m) {
    const drawingId = url.searchParams.get("drawing_id") || null;
    const status = url.searchParams.get("status") || "open";
    sendJson(
      res,
      200,
      envelope({ project_id: m[1], drawing_id: drawingId, findings: reviewFindingRows(m[1], drawingId, status) }, requestId),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/sheets$/);
  if (req.method === "GET" && m) {
    const projectId = m[1];
    sendJson(res, 200, envelope({ project_id: projectId, sheets: SHEETS[projectId] ?? [] }, requestId));
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/sheets\/([^/]+)\/regions$/);
  if (req.method === "GET" && m) {
    sendJson(
      res,
      200,
      envelope(
        { project_id: m[1], drawing_id: m[2], regions: REGIONS[`${m[1]}:${m[2]}`] ?? [] },
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/sheets\/([^/]+)\/render$/);
  if (req.method === "GET" && m) {
    const kind = url.searchParams.get("kind") || "working_set";
    const regionId = url.searchParams.get("region_id");
    const dpi = Number(url.searchParams.get("dpi") || 96);
    const stem = kind === "sheet" ? m[2] : regionId || "主体1";
    const aligned = kind !== "sheet" || fullSheetAligned(m[1], m[2]);
    sendJson(
      res,
      200,
      envelope(
        {
          project_id: m[1],
          drawing_id: m[2],
          kind,
          region_id: kind === "working_set" ? stem : null,
          dpi,
          source: kind !== "sheet" ? "shower_cache" : aligned ? "presenter_cache" : "compiler_preview",
          pixel_size: [960, 600],
          png_url: `/api/v1/media/${m[1]}/${m[2]}/${stem}@${dpi}.png`,
          cache_hit: true,
          world_xyxy: [-154386.62, -16595.78, -119296.53, 5134.26],
          hit_index_status: aligned ? "ready" : "unavailable",
        },
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/sheets\/([^/]+)\/hit-index$/);
  if (req.method === "GET" && m) {
    const kind = url.searchParams.get("kind") || "working_set";
    const regionId = url.searchParams.get("region_id");
    const dpi = Number(url.searchParams.get("dpi") || 96);
    sendJson(res, 200, envelope(mockHitIndex(m[1], m[2], kind, regionId, dpi), requestId));
    return;
  }

  if (req.method === "GET" && path.startsWith("/api/v1/media/")) {
    res.writeHead(200, { "Content-Type": "image/png", "Content-Length": SAMPLE_PNG.length });
    res.end(SAMPLE_PNG);
    return;
  }

  if (req.method === "GET" && path === "/api/v1/capabilities") {
    sendJson(res, 200, envelope(capabilities(), requestId));
    return;
  }
  if (req.method === "GET" && path === "/api/v1/skills") {
    sendJson(res, 200, envelope(SKILLS, requestId));
    return;
  }
  if (req.method === "GET" && path === "/api/v1/playbooks") {
    sendJson(res, 200, envelope(PLAYBOOKS, requestId));
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/readiness\/3d$/);
  if (req.method === "GET" && m) {
    sendJson(
      res,
      200,
      envelope(
        {
          ready: false,
          has_building_model: false,
          has_l7_geometry: false,
          artifact_kind: "matplotlib_png_views",
          interactive: false,
          reason_codes: ["missing_building_model"],
          producer: "cdm_ir.preview.model3d",
          note: "3D 模块在有 building_objects.jsonl 时输出轴测/分层 PNG，不是可旋转网格。",
        },
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/objects$/);
  if (req.method === "GET" && m) {
    sendJson(res, 200, envelope([], requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/sessions") {
    const kind = url.searchParams.get("kind") || "chat";
    if (kind !== "chat") {
      sendJson(res, 400, fail("bad_request", "kind must be chat", requestId));
      return;
    }
    const projectId = url.searchParams.get("project_id");
    const items = [...sessions.values()]
      .filter((session) => session.kind === "chat" && String(session.session_id).startsWith("desktop:"))
      .filter((session) => !projectId || session.project_id === projectId)
      .map((session) => ({
        session_id: session.session_id,
        project_id: session.project_id,
        drawing_id: session.drawing_id,
        region_id: session.region_id,
        title: session.title,
        first_message: session.first_message,
        created_at: session.created_at,
        updated_at: session.updated_at,
        provider: session.provider,
        kind: session.kind,
        status: session.status,
        turn_count: session.turn_count,
      }))
      .sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)));
    sendJson(res, 200, envelope({ sessions: items }, requestId));
    return;
  }

  if (req.method === "POST" && path === "/api/v1/sessions") {
    const body = await readBody(req);
    let provider = body.provider ?? "scripted";
    if (provider === "live") provider = "cursor-cli";
    if (!["scripted", "cursor-cli", "codex-cli"].includes(provider)) {
      sendJson(res, 400, fail("bad_request", "unknown provider", requestId));
      return;
    }
    if (body.timeout_seconds != null) {
      const timeout = Number(body.timeout_seconds);
      if (!Number.isInteger(timeout) || timeout < 15 || timeout > 600) {
        sendJson(res, 400, fail("bad_request", "timeout_seconds out of range", requestId));
        return;
      }
    }
    const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
    const sessionId = `desktop:${body.project_id}:${stamp}`;
    const skillIds = body.skill_ids ?? [
      "constitution.grounded",
      "discipline.structure",
      "drawing.structure_plan",
      "task.axis_analysis",
    ];
    const createdAt = nowIso();
    const session = {
      session_id: sessionId,
      project_id: body.project_id,
      drawing_id: body.drawing_id,
      region_id: body.region_id ?? null,
      title: "新对话",
      first_message: null,
      created_at: createdAt,
      updated_at: createdAt,
      provider,
      kind: "chat",
      status: "idle",
      turn_count: 0,
      timeout_seconds: body.timeout_seconds,
      stop_reason: null,
      events: [],
      chat_items: [],
      turn_id: "turn-0",
      busy: false,
    };
    sessions.set(sessionId, session);
    sendJson(
      res,
      200,
      envelope(
        {
          session_id: sessionId,
          project_id: body.project_id,
          runtime_root: join(REPO_ROOT, ".runtime/desktop-projects", body.project_id ?? "example-structure"),
          project_ref: `project:${body.project_id}`,
          provider,
          skill_ids: skillIds,
          status: "idle",
          timeout_seconds: body.timeout_seconds,
        },
        requestId,
      ),
    );
    return;
  }

  m = path.match(/^\/api\/v1\/sessions\/([^/]+)\/messages$/);
  if (req.method === "POST" && m) {
    const session = sessions.get(m[1]);
    if (!session) {
      sendJson(res, 404, fail("not_found", "session not found", requestId));
      return;
    }
    if (session.busy) {
      sendJson(res, 409, fail("session_busy", "session is running", requestId));
      return;
    }
    const body = await readBody(req);
    if (body.provider === "live") session.provider = "cursor-cli";
    else if (body.provider) session.provider = body.provider;
    if (body.timeout_seconds != null) session.timeout_seconds = body.timeout_seconds;
    const text = String(body.text ?? "").replace(/\s+/g, " ").trim();
    if (!session.first_message && text) {
      const clipped = text.slice(0, 40);
      session.first_message = clipped;
      session.title = clipped;
    }
    session.turn_count = (session.turn_count ?? 0) + 1;
    session.updated_at = nowIso();
    session.busy = true;
    session.status = "running";
    session.turn_id = `turn-${Number(String(session.turn_id).replace("turn-", "")) + 1}`;
    finishTurn(session, body.text ?? "");
    setTimeout(() => {
      session.busy = false;
    }, 400);
    sendJson(res, 202, envelope({ session_id: session.session_id, turn_id: session.turn_id, status: "running" }, requestId));
    return;
  }

  m = path.match(/^\/api\/v1\/sessions\/([^/]+)\/events$/);
  if (req.method === "GET" && m) {
    const session = sessions.get(m[1]);
    if (!session) {
      sendJson(res, 404, fail("not_found", "session not found", requestId));
      return;
    }
    const after = Number(url.searchParams.get("after_sequence") || 0);
    sendJson(
      res,
      200,
      envelope(
        {
          session_id: session.session_id,
          status: session.status,
          stop_reason: session.stop_reason,
          head_sequence: session.events.length,
          events: session.events.filter((event) => event.sequence > after),
          chat_items: session.chat_items,
        },
        requestId,
      ),
    );
    return;
  }

  if (req.method === "POST" && path === "/api/v1/ui/state") {
    const body = await readBody(req);
    const required = ["schema_version", "client_id", "project_id", "connected", "view_mode", "drawing_id", "updated_at"];
    const missing = required.filter((key) => !(key in body));
    const extra = Object.keys(body).filter((key) => !UI_STATE_KEYS.has(key));
    if (
      missing.length
      || extra.length
      || !UI_STATE_SCHEMA_VERSIONS.has(body.schema_version)
      || typeof body.connected !== "boolean"
    ) {
      sendJson(res, 400, fail("bad_request", "invalid ui state", requestId, "BridgeError"));
      return;
    }
    if (!["2d", "3d", "playbook"].includes(body.view_mode)) {
      sendJson(res, 400, fail("bad_request", "view_mode must be 2d, 3d, or playbook", requestId, "BridgeError"));
      return;
    }
    if ("interaction_mode" in body && !INTERACTION_MODES.has(body.interaction_mode)) {
      sendJson(res, 400, fail("bad_request", "interaction_mode must be shower or interactor", requestId, "BridgeError"));
      return;
    }
    if ("display_mode" in body && !DISPLAY_MODES.has(body.display_mode)) {
      sendJson(res, 400, fail("bad_request", "display_mode must be shower, interactor, or building", requestId, "BridgeError"));
      return;
    }
    if ("rotation" in body && ![0, 90, 180, 270].includes(body.rotation)) {
      sendJson(res, 400, fail("bad_request", "rotation must be 0, 90, 180, or 270", requestId, "BridgeError"));
      return;
    }
    if ("interaction_tool" in body && !INTERACTION_TOOLS.has(body.interaction_tool)) {
      sendJson(res, 400, fail("bad_request", "interaction_tool must be pick or box", requestId, "BridgeError"));
      return;
    }
    const overlay = body.finding_overlay;
    if (overlay !== undefined && overlay !== null) {
      const valid =
        body.schema_version === "1.3.0"
        && typeof overlay === "object"
        && Object.keys(overlay).every((key) => FINDING_OVERLAY_KEYS.has(key))
        && typeof overlay.drawing_id === "string"
        && typeof overlay.visible === "boolean"
        && Array.isArray(overlay.shown_finding_ids)
        && overlay.shown_finding_ids.length <= 50
        && overlay.shown_finding_ids.every((id) => typeof id === "string");
      if (!valid) {
        sendJson(res, 400, fail("bad_request", "invalid finding_overlay", requestId, "BridgeError"));
        return;
      }
    }
    const existing = uiStates.get(body.project_id);
    if (existing && Date.parse(body.updated_at) < Date.parse(existing.updated_at)) {
      sendJson(res, 200, envelope({ accepted: false, updated_at: existing.updated_at }, requestId));
      return;
    }
    uiStates.set(body.project_id, body);
    sendJson(res, 200, envelope({ accepted: true, updated_at: body.updated_at }, requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/ui/state") {
    const projectId = url.searchParams.get("project_id");
    if (!projectId) {
      sendJson(res, 400, fail("bad_request", "project_id is required", requestId, "BridgeError"));
      return;
    }
    sendJson(res, 200, envelope(uiStates.get(projectId) ?? null, requestId));
    return;
  }

  if (req.method === "POST" && path === "/api/v1/ui/ack") {
    const body = await readBody(req);
    if (!body.request_id || !body.client_id || !["applied", "failed"].includes(body.status)) {
      sendJson(res, 400, fail("bad_request", "invalid ack", requestId, "BridgeError"));
      return;
    }
    const record = uiCommands.get(body.request_id);
    if (!record) {
      sendJson(res, 404, fail("not_found", `unknown request_id: ${body.request_id}`, requestId, "BridgeError"));
      return;
    }
    record.status = body.status;
    const snapshot = uiStates.get(record.project_id);
    if (snapshot) {
      snapshot.last_command = {
        request_id: body.request_id,
        status: body.status,
        reason_code: body.reason_code ?? null,
      };
      snapshot.updated_at = nowIso();
    }
    sendJson(res, 200, envelope({ request_id: body.request_id, status: body.status }, requestId));
    return;
  }

  if (req.method === "POST" && path === "/api/v1/ui/commands") {
    const body = await readBody(req);
    const projectId = body.project_id || "example-structure";
    const command = completeRevealCommand(projectId, body.command || {});
    if (!command.action || !command.request_id) {
      sendJson(res, 400, fail("bad_request", "command.action and request_id required", requestId, "BridgeError"));
      return;
    }
    broadcastDisplayCommand(projectId, command);
    sendJson(res, 200, envelope({ accepted: true, request_id: command.request_id }, requestId));
    return;
  }

  if (req.method === "GET" && path === "/api/v1/ui/events") {
    const projectId = url.searchParams.get("project_id");
    const clientId = url.searchParams.get("client_id");
    if (!projectId || !clientId) {
      sendJson(res, 400, fail("bad_request", "project_id and client_id are required", requestId, "BridgeError"));
      return;
    }
    res.writeHead(200, {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache",
      Connection: "keep-alive",
      "X-Request-Id": requestId,
    });
    const sub = { projectId, clientId, res };
    uiSubscribers.push(sub);
    const timer = setInterval(() => {
      try {
        res.write(": ping\n\n");
      } catch {
        /* closed */
      }
    }, 15000);
    req.on("close", () => {
      clearInterval(timer);
      const index = uiSubscribers.indexOf(sub);
      if (index >= 0) uiSubscribers.splice(index, 1);
    });
    return;
  }

  m = path.match(/^\/api\/v1\/projects\/([^/]+)\/intake$/);
  if (req.method === "POST" && m) {
    sendJson(
      res,
      200,
      envelope(
        {
          session_id: `deterministic:intake_pipeline:${Date.now()}`,
          playbook_id: "intake_pipeline",
          stop_reason: "completed",
          sheet_count: (SHEETS[m[1]] ?? []).length,
          digest_fresh: true,
        },
        requestId,
      ),
    );
    return;
  }

  if (req.method === "POST" && path === "/api/v1/playbooks/run") {
    const body = await readBody(req);
    const sessionId = `deterministic:${body.playbook_id ?? "axis_grid_pipeline"}:${Date.now()}`;
    const session = {
      session_id: sessionId,
      status: "running",
      stop_reason: null,
      events: [],
      chat_items: [],
      turn_id: "turn-1",
      busy: true,
    };
    sessions.set(sessionId, session);
    finishPlaybook(session);
    setTimeout(() => {
      session.busy = false;
    }, 400);
    sendJson(
      res,
      202,
      envelope(
        { session_id: sessionId, playbook_id: body.playbook_id ?? "axis_grid_pipeline", status: "running" },
        requestId,
      ),
    );
    return;
  }

  sendJson(res, 404, fail("not_found", `no route ${path}`, requestId));
}

function writeRuntime(port) {
  const runtimeDir = RUNTIME_DIR;
  mkdirSync(runtimeDir, { recursive: true });
  const payload = {
    host: HOST,
    port,
    origin: `http://${HOST}:${port}`,
    pid: process.pid,
    outputs_dir: PROJECTS.outputs_dir,
    runtime_dir: runtimeDir,
    mock: true,
    note: "DEV-ONLY mock-bridge.mjs",
  };
  writeFileSync(join(runtimeDir, "desktop-bridge.json"), `${JSON.stringify(payload, null, 2)}\n`);
}

function listen(index = 0) {
  if (index >= PORTS.length) {
    console.error("[mock-bridge] bind_failed 18765-18775");
    process.exit(1);
  }
  const port = PORTS[index];
  const server = createServer((req, res) => {
    void handle(req, res, port).catch((error) => {
      sendJson(res, 500, fail("internal", String(error), randomUUID()));
    });
  });
  server.on("error", (error) => {
    if (error && error.code === "EADDRINUSE") listen(index + 1);
    else throw error;
  });
  server.listen(port, HOST, () => {
    writeRuntime(port);
    console.log(`[mock-bridge] DEV-ONLY listening http://${HOST}:${port}`);
  });
}

listen();
