(function () {
  "use strict";

  const Core = window.CDMIR3D;
  const Engine = window.CDMIR3DEngine;
  const Card = window.CDMIR3DCard;
  const GL = window.CDMIR3DGL;
  const Stage = window.CDMIR3DStage;
  const VIEWER_VERSION = "2.2.0";
  const BOOT_AT = performance.now();
  const DISCIPLINE_LABELS = {
    architecture: "建筑",
    structure: "结构",
    electrical: "电气",
    hvac: "暖通",
    plumbing: "给排水"
  };
  const MANIFEST_SCHEMA_IDS = {
    "cdm.shower3d_web_manifest/1.0.0": true,
    "cdm.shower3d_web_manifest/1.1.0": true
  };
  const ASSUMED_STOREY_HEIGHT_M = 3.0;
  const NO_STOREY = "__none__";
  const LIST_LIMIT = 200;
  const PIN_LIMIT = 300;
  const FLAG = { VISIBLE: 1, SELECTED: 2, HOVER: 4, FRESH: 8, REVIEW: 16, MULTI: 32, ASSEMBLY: 64, GHOST: 128 };
  // The structural look: a light sky, a sun from the south-east, and (on a GPU) shadows, a
  // ground plate and ambient occlusion. The classic look is the dark one the viewer always had.
  const SKY = { top: [0.56, 0.71, 0.90], bottom: [0.94, 0.96, 0.98] };
  const DARK = { top: [0.075, 0.115, 0.175], bottom: [0.035, 0.05, 0.08] };
  const SUN_STRUCTURAL = [0.55, -0.38, 0.74];
  const GROUND = { color: [0.83, 0.84, 0.84], line: [0.30, 0.38, 0.50, 0.5], margin: 7 };
  // Growth animation: seconds for the whole building at 1×, the share of the timeline a member
  // takes to settle, and the height it comes down from.
  const GROW = { seconds: 18, window: 0.012, drop: 2.4 };
  const GHOST_ALPHA = 46;
  const dom = {
    app: document.getElementById("app"),
    workspace: document.getElementById("workspace"),
    canvas: document.getElementById("viewport"),
    overlay: document.getElementById("overlay"),
    sceneSelect: document.getElementById("scene-select"),
    storeySelect: document.getElementById("storey-select"),
    sectionStorey: document.getElementById("section-storey"),
    explodeToggle: document.getElementById("explode-toggle"),
    explodeRange: document.getElementById("explode-range"),
    storeyPicker: document.getElementById("storey-picker"),
    lookSwitch: document.getElementById("look-switch"),
    fxToggle: document.getElementById("fx-toggle"),
    qaToggle: document.getElementById("qa-toggle"),
    gridToggle: document.getElementById("grid-toggle"),
    growButton: document.getElementById("grow-button"),
    tourButton: document.getElementById("tour-button"),
    shotButton: document.getElementById("shot-button"),
    stageBanner: document.getElementById("stage-banner"),
    storeyRail: document.getElementById("storey-rail"),
    timeline: document.getElementById("timeline"),
    growPlay: document.getElementById("grow-play"),
    growRange: document.getElementById("grow-range"),
    growStage: document.getElementById("grow-stage"),
    growSpeed: document.getElementById("grow-speed"),
    growClose: document.getElementById("grow-close"),
    tourCaption: document.getElementById("tour-caption"),
    disciplineFilters: document.getElementById("discipline-filters"),
    contextToggle: document.getElementById("context-toggle"),
    dimensionToggle: document.getElementById("dimension-toggle"),
    edgeToggle: document.getElementById("edge-toggle"),
    lightToggle: document.getElementById("light-toggle"),
    findingToggle: document.getElementById("finding-toggle"),
    fitButton: document.getElementById("fit-button"),
    viewPresets: document.getElementById("view-presets"),
    leftToggle: document.getElementById("left-toggle"),
    search: document.getElementById("object-search"),
    searchCount: document.getElementById("search-count"),
    searchIsolate: document.getElementById("search-isolate"),
    isolateClear: document.getElementById("isolate-clear"),
    layerToggles: document.getElementById("layer-toggles"),
    indicativeToggle: document.getElementById("indicative-toggle"),
    indicativeRow: document.getElementById("indicative-row"),
    indicativeCount: document.getElementById("indicative-count"),
    canvasLegend: document.getElementById("canvas-legend"),
    storeyToggles: document.getElementById("storey-toggles"),
    sectionEnable: document.getElementById("section-enable"),
    sectionControls: document.getElementById("section-controls"),
    sectionReset: document.getElementById("section-reset"),
    findingList: document.getElementById("finding-list"),
    findingCount: document.getElementById("finding-count"),
    shardBanner: document.getElementById("shard-banner"),
    emptyScene: document.getElementById("empty-scene"),
    omissionsSection: document.getElementById("omissions-section"),
    title: document.getElementById("scene-title"),
    summary: document.getElementById("scene-summary"),
    badges: document.getElementById("scene-badges"),
    objectList: document.getElementById("object-list"),
    infoCard: document.getElementById("info-card"),
    infoClose: document.getElementById("info-close"),
    selectionTitle: document.getElementById("selection-title"),
    selectionSubtitle: document.getElementById("selection-subtitle"),
    selectionCard: document.getElementById("selection-card"),
    omissionList: document.getElementById("omission-list"),
    loading: document.getElementById("loading"),
    error: document.getElementById("error"),
    hud: document.getElementById("hud"),
    hoverTip: document.getElementById("hover-tip"),
    toast: document.getElementById("toast"),
    statusLeft: document.getElementById("status-left"),
    statusRight: document.getElementById("status-right")
  };

  let ctx = null;
  const COLORS = {
    solidArchitecture: "#55b9d7",
    solidStructure: "#7f91e8",
    outline: "#f7b955",
    conflicted: "#ff5868",
    void: "#57dfcf",
    omitted: "#9a6477",
    context: "#6e7d91",
    selected: "#fff19a",
    review: "#ef4245",
    assembly: "#f7a428",
    dimension: "#ecf5ff",
    dimensionDerived: "#8de2d1",
    dimensionUnresolved: "#f7b955"
  };
  const state = {
    manifest: null,
    scene: null,
    sceneEntry: null,
    selectedId: null,
    focusedId: null,
    multiIds: null,
    hoverId: null,
    isolateIds: null,
    boxSelect: false,
    marquee: null,
    records: [],
    allRecords: [],
    byId: new Map(),
    visible: [],
    hitRegions: [],
    hitFaces: [],
    // The opening view: the long front in three-quarter view, low enough for the storeys to read.
    camera: { azimuth: -1.95, elevation: 0.45, target: [0, 0, 0], zoom: 40, pan: [0, 0] },
    drag: null,
    needsFit: true,
    loadToken: 0,
    syncingFacets: false,
    loadedShards: [],
    wideScope: false,
    parentScope: "",
    lod: null,
    mode: "canvas2d",
    gl: null,
    glError: "",
    buffers: null,
    stateBytes: null,
    lastStates: null,
    storeyModel: { kind: "none", storeys: [] },
    levels: [],
    palette: "structural",
    ghost: false,
    ghosts: [],
    grid: undefined,
    sequence: null,
    grow: { active: false, t: 1, playing: false, speed: 1, last: 0, raf: 0 },
    tour: null,
    fade: null,
    explodeOverride: null,
    pendingFit: null,
    fxArmed: false,
    hitPin: false,
    section: { enabled: false, bounds: null, min: [0, 0, 0], max: [0, 0, 0] },
    hostFindings: [],
    sourceIndex: null,
    pins: [],
    pinsPartial: false,
    raf: 0,
    hoverRaf: 0,
    hoverPoint: null,
    tween: null,
    infoDismissed: false,
    timings: { boot_ms: null, scene_ms: null, build_ms: null, ready_ms: null, marks: [] },
    outbox: [],
    outboxTotal: 0,
    frames: { last: 0, samples: [], fps: null },
    quality: { scale: 1, level: 0, moving: false, pace: 0, slow: 0, fast: 0, check: 0, before: 0, failed: -1, frozen: false, camera: "", timer: 0, locked: false, softScale: 0.5, softOverlay: "review" }
  };

  // ------------------------------------------------------------------ boot and scene loading

  async function boot() {
    try {
      if (!Core || Core.VERSION !== VIEWER_VERSION || !Engine || !Card || !Stage) throw new Error("3D_Shower 本地核心资产版本不匹配");
      mark("script");
      setupRenderer();
      mark("renderer");
      state.manifest = window.CDM_IR_3D_MANIFEST || await fetchJson("manifest.json");
      validateManifest(state.manifest);
      renderSceneOptions();
      renderFacetControls();
      applyUrlControls();
      bindEvents();
      state.timings.boot_ms = performance.now() - BOOT_AT;
      if (!state.manifest.scenes.length) {
        showEmptyViewer();
        postToParent({ type: "cdm-shower3d-ready", renderer: state.mode, viewer_version: VIEWER_VERSION });
        return;
      }
      const params = new URLSearchParams(location.search);
      const requested = params.get("scene");
      const facetRequested = Boolean(params.get("storey") || params.get("discipline"));
      const facetToken = composeFacetScope();
      const facetEntry = facetRequested ? findShardByScope(facetToken) : null;
      const initial = facetEntry || sceneEntry(requested) || sceneEntry(state.manifest.default_scene_id) || state.manifest.scenes[0];
      const requestedScope = Core.canonicalizeScope(params.get("scope") || (initial && initial.scope) || "");
      if (Core.isWideScope(requestedScope) && state.manifest.shard_index) {
        await loadWideScope(requestedScope, { keepFacets: facetRequested, storeyHint: dom.storeySelect.value });
      } else {
        await loadScene(initial.scene_id, { keepFacets: facetRequested });
      }
      if (facetRequested && !facetEntry && !state.wideScope) showShardBanner("无对应分片");
      applyUrlStage(params);
      postToParent(Object.assign({ type: "cdm-shower3d-ready", renderer: state.mode, viewer_version: VIEWER_VERSION }, updateRuntime()));
    } catch (error) {
      showError(error);
    }
  }

  // Named points on the page clock (ms since navigation start) for the load-time breakdown.
  function mark(name) {
    state.timings.marks.push([name, Math.round(performance.now() * 10) / 10]);
  }

  function bindCanvasEvents() {
    dom.canvas.addEventListener("pointerdown", pointerDown);
    dom.canvas.addEventListener("pointermove", pointerMove);
    dom.canvas.addEventListener("pointerup", pointerUp);
    dom.canvas.addEventListener("pointercancel", pointerUp);
    dom.canvas.addEventListener("pointerleave", () => setHover(null));
    dom.canvas.addEventListener("dblclick", onDoubleClick);
    dom.canvas.addEventListener("contextmenu", (event) => event.preventDefault());
    dom.canvas.addEventListener("wheel", wheel, { passive: false });
  }

  // A WebGL failure after start-up (a shader the driver rejects) drops to the Canvas 2D painter.
  function degradeToCanvas2d(error) {
    state.glError = String(error && error.message || error);
    state.gl = null;
    state.mode = "canvas2d";
    const fresh = dom.canvas.cloneNode(false);
    dom.canvas.replaceWith(fresh);
    dom.canvas = fresh;
    dom.overlay.hidden = true;
    ctx = dom.canvas.getContext("2d");
    dom.app.dataset.renderer = state.mode;
    applyLook();
    bindCanvasEvents();
    resizeCanvas();
  }

  // WebGL2 when the browser has it; the Canvas 2D painter stays as the fallback.
  function setupRenderer() {
    const params = new URLSearchParams(location.search);
    if (params.get("renderer") !== "canvas2d" && GL) {
      try {
        state.gl = GL.createRenderer(dom.canvas, {
          antialias: params.get("msaa") !== "0",
          plainBoxes: params.has("boxes") ? params.get("boxes") === "plain" : null,
          onRestore: () => { state.lastStates = null; syncColors(); invalidate(); }
        });
        // A software GL is given a context without multisampling, which takes a fresh canvas.
        if (state.gl && state.gl.canvas && state.gl.canvas !== dom.canvas) {
          dom.canvas.replaceWith(state.gl.canvas);
          dom.canvas = state.gl.canvas;
        }
      } catch (error) {
        state.gl = null;
        state.glError = String(error && error.message || error);
        const fresh = dom.canvas.cloneNode(false);
        dom.canvas.replaceWith(fresh);
        dom.canvas = fresh;
      }
    }
    if (state.gl) {
      state.mode = "webgl2";
      ctx = dom.overlay.getContext("2d");
    } else {
      state.mode = "canvas2d";
      dom.overlay.hidden = true;
      ctx = dom.canvas.getContext("2d");
    }
    dom.app.dataset.renderer = state.mode;
    if (params.get("look") === "category" || params.get("look") === "structural") state.palette = params.get("look");
    if (dom.fxToggle && params.get("fx") === "0") dom.fxToggle.checked = false;
    if (dom.qaToggle && params.get("qa") === "1") dom.qaToggle.checked = true;
    if (dom.gridToggle && params.get("grid") === "0") dom.gridToggle.checked = false;
    applyLook();
  }

  function validateManifest(manifest) {
    if (!manifest || !MANIFEST_SCHEMA_IDS[manifest.schema_id]) throw new Error("根 manifest 版本不受支持");
    if (!Array.isArray(manifest.scenes)) throw new Error("根 manifest 缺少 scenes");
    const ids = new Set();
    manifest.scenes.forEach((entry) => {
      if (!entry.scene_id || !entry.data_path) throw new Error("场景索引缺少 scene_id/data_path");
      if (ids.has(entry.scene_id)) throw new Error(`场景索引 id 重复：${entry.scene_id}`);
      ids.add(entry.scene_id);
    });
  }

  function renderSceneOptions() {
    dom.sceneSelect.replaceChildren();
    if (!state.manifest.scenes.length) {
      const option = new Option("尚无 SceneBundle", "");
      dom.sceneSelect.add(option);
      dom.sceneSelect.disabled = true;
      return;
    }
    state.manifest.scenes.forEach((entry) => dom.sceneSelect.add(new Option(entry.label, entry.scene_id)));
  }

  function facets() {
    return (state.manifest && state.manifest.facets) || {};
  }

  function renderFacetControls() {
    const storeys = facets().storeys || [];
    const current = dom.storeySelect.value;
    dom.storeySelect.replaceChildren();
    dom.storeySelect.add(new Option("全部楼层", ""));
    storeys.forEach((storey) => dom.storeySelect.add(new Option(storey, storey)));
    if ([...dom.storeySelect.options].some((option) => option.value === current)) {
      dom.storeySelect.value = current;
    }
    if (dom.sectionStorey) {
      const cut = dom.sectionStorey.value;
      dom.sectionStorey.replaceChildren();
      dom.sectionStorey.add(new Option("全部已载层", ""));
      storeys.forEach((storey) => dom.sectionStorey.add(new Option(storey, storey)));
      if ([...dom.sectionStorey.options].some((option) => option.value === cut)) {
        dom.sectionStorey.value = cut;
      }
    }
    const disciplines = facets().disciplines || [];
    const previous = new Set(
      [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")]
        .filter((box) => box.checked)
        .map((box) => box.value)
    );
    const keepChecks = previous.size > 0;
    dom.disciplineFilters.replaceChildren();
    const legend = document.createElement("legend");
    legend.textContent = "专业";
    dom.disciplineFilters.appendChild(legend);
    disciplines.forEach((id) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = id;
      input.dataset.discipline = id;
      input.checked = keepChecks ? previous.has(id) : true;
      input.addEventListener("change", onFacetChange);
      label.append(input, document.createTextNode(" " + (DISCIPLINE_LABELS[id] || id)));
      dom.disciplineFilters.appendChild(label);
    });
    dom.disciplineFilters.hidden = disciplines.length < 2;
    dom.storeySelect.parentElement.hidden = storeys.length === 0;
  }

  function selectedDisciplines() {
    const boxes = [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")];
    const checked = boxes.filter((box) => box.checked).map((box) => box.value);
    if (!boxes.length || checked.length === 0 || checked.length === boxes.length) return [];
    return checked;
  }

  function composeFacetScope() {
    const storey = String(dom.storeySelect.value || "").trim();
    const active = selectedDisciplines();
    if (active.length > 1) return null;
    const discipline = active[0] || "";
    if (!storey && !discipline) return "project";
    if (!storey && discipline) return "discipline:" + discipline;
    if (storey && !discipline) return storey;
    return "discipline:" + discipline + "+" + storey;
  }

  function findShardByScope(token) {
    if (!token || !state.manifest) return null;
    return state.manifest.scenes.find((entry) => entry.scope === token) || null;
  }

  function onFacetChange(event) {
    if (state.syncingFacets) return;
    const storeyEvent = event && event.target === dom.storeySelect;
    if (state.wideScope && !storeyEvent) {
      renderObjectList();
      fitVisible();
      updateRuntime();
      updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
      return;
    }
    if (state.wideScope && storeyEvent) {
      hideShardBanner();
      loadWideScope(state.parentScope || "project", {
        keepFacets: true,
        storeyHint: dom.storeySelect.value
      }).catch(showError);
      return;
    }
    const token = composeFacetScope();
    const entry = findShardByScope(token);
    if (!entry) {
      showShardBanner("无对应分片");
      updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
      return;
    }
    hideShardBanner();
    loadScene(entry.scene_id, { keepFacets: true }).catch(showError);
  }

  function syncFacetControls(entry) {
    state.syncingFacets = true;
    try {
      const scope = String((entry && entry.scope) || "");
      let storey = "";
      const wanted = new Set();
      if (Array.isArray(entry && entry.storey_refs) && entry.storey_refs.length) {
        storey = String(entry.storey_refs[0]);
      }
      if (scope.startsWith("storey:")) storey = scope;
      if (scope.includes("+storey:")) {
        const parts = scope.split("+");
        storey = parts[1] || storey;
        if (parts[0].startsWith("discipline:")) wanted.add(parts[0].slice("discipline:".length));
      } else if (scope.startsWith("discipline:")) {
        wanted.add(scope.slice("discipline:".length));
      }
      (entry && entry.disciplines || []).forEach((id) => wanted.add(String(id)));
      if ([...dom.storeySelect.options].some((option) => option.value === storey)) {
        dom.storeySelect.value = storey;
      } else {
        dom.storeySelect.value = "";
      }
      const boxes = [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")];
      boxes.forEach((box) => {
        box.checked = wanted.size ? wanted.has(box.value) : true;
      });
    } finally {
      state.syncingFacets = false;
    }
  }

  function applyUrlControls() {
    const params = new URLSearchParams(location.search);
    const storey = params.get("storey") || "";
    const discipline = params.get("discipline") || "";
    if (params.get("scope") === "project" || params.get("scope") === "building") {
      state.wideScope = true;
      state.parentScope = "project";
    }
    state.urlLayers = (params.get("layers") || "").split(",").map((item) => item.trim()).filter(Boolean);
    if (storey && [...dom.storeySelect.options].some((option) => option.value === storey)) {
      dom.storeySelect.value = storey;
    }
    if (discipline) {
      [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")].forEach((box) => {
        box.checked = box.value === discipline;
      });
    }
    if (params.get("panel") === "0") dom.workspace.classList.add("left-collapsed");
    if (params.get("indicative") === "0" && dom.indicativeToggle) dom.indicativeToggle.checked = false;
    if (params.get("legend") === "0" && dom.canvasLegend) dom.canvasLegend.dataset.off = "1";
  }

  function showShardBanner(message) {
    if (!dom.shardBanner) return;
    dom.shardBanner.textContent = message || "无对应分片";
    dom.shardBanner.hidden = false;
  }

  function hideShardBanner() {
    if (!dom.shardBanner) return;
    dom.shardBanner.hidden = true;
  }

  function sceneEntry(id) {
    if (!id) return null;
    return state.manifest.scenes.find((entry) => entry.scene_id === id || entry.scene_id.replace(":", "-") === id) || null;
  }

  function isObjectScope(scope) {
    return scope === "objects" || String(scope || "").startsWith("object:");
  }

  async function loadScene(id, options) {
    const entry = sceneEntry(id);
    if (!entry) throw new Error(`场景不存在：${id}`);
    const token = ++state.loadToken;
    dom.loading.hidden = false;
    dom.error.hidden = true;
    window.CDM_IR_3D_SCENE = undefined;
    mark("fetch");
    const scene = await fetchScene(entry);
    mark("fetched");
    if (token !== state.loadToken) return;
    if (scene.scene_id !== entry.scene_id || scene.content_hash !== entry.content_hash) throw new Error("scene.data.js 与根 manifest 不一致");
    state.wideScope = false;
    state.parentScope = "";
    state.loadedShards = [entry.scope || scene.request.scope].filter(Boolean);
    installScene(scene, entry, options);
    state.selectedId = isObjectScope(scene.request.scope) && scene.objects.length ? scene.objects[0].scene_object_id : null;
    dom.dimensionToggle.checked = isObjectScope(scene.request.scope);
    finishSceneLoad(entry);
  }

  async function loadWideScope(scope, options) {
    const token = Core.canonicalizeScope(scope);
    state.wideScope = true;
    state.parentScope = token;
    const paints = Core.firstPaintScopes(state.manifest.shard_index, token, options && options.storeyHint);
    const entries = paints.map(findShardByScope).filter(Boolean);
    if (!entries.length) {
      const fallback = findShardByScope(token);
      if (!fallback) throw new Error("无对应分片");
      return loadScene(fallback.scene_id, options);
    }
    await loadMergedShards(entries, {
      parentScope: token,
      neighbor: neighborStoreyEntry(token, entries[0]),
      keepFacets: options && options.keepFacets
    });
  }

  function neighborStoreyEntry(parentScope, primary) {
    const storeys = facets().storeys || [];
    const current = ((primary && primary.storey_refs) || [])[0];
    const index = storeys.indexOf(current);
    if (index < 0 || index + 1 >= storeys.length) return null;
    const next = storeys[index + 1];
    return findShardByScope(parentScope === "project" ? next : parentScope + "+" + next);
  }

  async function loadMergedShards(entries, options) {
    const token = ++state.loadToken;
    dom.loading.hidden = false;
    const parts = [];
    for (let index = 0; index < entries.length; index += 1) {
      const scene = await fetchScene(entries[index]);
      if (token !== state.loadToken) return;
      parts.push({ entry: entries[index], scene: scene, context: false });
    }
    if (options && options.neighbor) {
      const scene = await fetchScene(options.neighbor);
      if (token !== state.loadToken) return;
      parts.push({ entry: options.neighbor, scene: scene, context: true });
    }
    state.loadedShards = parts.map((part) => part.entry.scope);
    mark("fetched");
    installScene(mergeScenes(parts, options.parentScope), entries[0], options);
    state.selectedId = null;
    finishSceneLoad(entries[0]);
  }

  // Everything that depends on the loaded objects: records, GPU buffers, filters, findings.
  function installScene(scene, entry, options) {
    const started = performance.now();
    state.scene = scene;
    state.sceneEntry = entry;
    state.focusedId = null;
    state.multiIds = null;
    state.hoverId = null;
    state.isolateIds = null;
    state.marquee = null;
    state.infoDismissed = false;
    state.records = buildRecords(scene);
    Object.assign(state.quality, { level: 0, failed: -1, frozen: false, slow: 0, fast: 0, check: 0, pace: 0 });
    state.needsFit = true;
    if (entry) dom.sceneSelect.value = entry.scene_id;
    if (!(options && options.keepFacets)) syncFacetControls(entry);
    stopShow();
    renderFamilyToggles();
    renderLegend();
    renderStoreyToggles();
    renderRail();
    resetSection();
    indexFindings();
    syncColors();
    applyLodBudget();
    state.timings.build_ms = performance.now() - started;
    mark("built");
  }

  function finishSceneLoad(entry) {
    updateRuntime();
    updateQuery(entry && entry.scene_id);
    renderSidebar();
    mark("sidebar");
    resizeCanvas();
    fitVisible();
    syncStage();
    render();
    if (state.gl && state.timings.ready_ms == null) state.gl.finish();
    mark("painted");
    dom.loading.hidden = true;
    dom.app.setAttribute("aria-busy", "false");
    if (state.timings.ready_ms == null) {
      state.timings.scene_ms = performance.now() - BOOT_AT;
      state.timings.ready_ms = performance.now();
    }
    // The first picture is drawn without shadows and occlusion, so that it is there as early as
    // it ever was; their buffers are set up for the frame after it.
    if (!state.fxArmed) {
      state.fxArmed = true;
      if (effectsOn()) invalidate();
    }
    updateRuntime();
  }

  function mergeScenes(parts, parentScope) {
    const seen = new Set();
    const objects = [];
    const context = [];
    const omissions = [];
    parts.forEach((part) => {
      (part.scene.objects || []).forEach((object) => {
        if (seen.has(object.scene_object_id)) return;
        seen.add(object.scene_object_id);
        if (part.context) context.push(object);
        else objects.push(object);
      });
      (part.scene.omissions || []).forEach((item) => omissions.push(item));
    });
    const base = (parts[0] && parts[0].scene) || { request: {}, counts: {} };
    const kind = parentScope === "project" ? "project" : "discipline";
    return {
      schema_id: base.schema_id,
      schema_version: base.schema_version,
      scene_id: base.scene_id,
      content_hash: base.content_hash,
      request: Object.assign({}, base.request, { scope: parentScope, scope_kind: kind }),
      objects: objects,
      context_objects: context,
      omissions: omissions,
      review_findings: base.review_findings,
      counts: Object.assign({}, base.counts, {
        objects: objects.length,
        context_objects: context.length,
        omissions: omissions.length
      }),
      empty: objects.length === 0,
      complete: base.complete,
      merged: true
    };
  }

  async function fetchScene(entry) {
    const raw = await loadScript(entry.data_path);
    return Core.validateScene(raw);
  }

  async function loadAllStoreyShards() {
    const parent = state.parentScope || "project";
    const storeys = facets().storeys || [];
    const entries = storeys.map((storey) => findShardByScope(parent === "project" ? storey : parent + "+" + storey)).filter(Boolean);
    if (!entries.length) return;
    await loadMergedShards(entries, { parentScope: parent, keepFacets: true });
  }

  function cloneForAssumedMesh(object) {
    const geometry = object.geometry ? Object.assign({}, object.geometry) : {};
    geometry.source_z_range_m = [0, ASSUMED_STOREY_HEIGHT_M];
    return Object.assign({}, object, { geometry: geometry });
  }

  function postToParent(payload) {
    state.outbox.push(payload);
    state.outboxTotal += 1;
    if (state.outbox.length > 64) state.outbox.shift();
    if (!window.parent || window.parent === window) return false;
    window.parent.postMessage(payload, "*");
    return true;
  }

  function makeRecord(object, context) {
    const record = {
      object: object,
      context: context,
      index: -1,
      family: Card.familyOf(object),
      group: Card.groupOf(object),
      indicative: Card.indicativeOf(object),
      filterKey: "",
      style: 0,
      lead: Card.isLead(object),
      storeys: [],
      storeyIndex: 0,
      review: [],
      assembly: [],
      bounds: null,
      assumed: false,
      drawable: false,
      haystack: null
    };
    record.filterKey = record.group + "/" + record.family;
    // What the renderer needs to know beyond colour and alpha: an indicative member is hatched,
    // and of two faces in one plane the higher depth rank shows (a beam over the slab it is
    // flush with, a sump or a pour strip over the slab it sits in).
    record.depthRank = Card.familyInfo(record.family).depth;
    record.style = (record.indicative ? 1 : 0) | ((record.depthRank == null ? 1 : record.depthRank) << 1);
    let mesh = null;
    // The face mesh is only needed by the Canvas 2D painter and by box selection there.
    Object.defineProperty(record, "mesh", {
      enumerable: false,
      get: function () {
        if (!mesh) {
          mesh = Core.meshObject(object);
          if (!(mesh.points && mesh.points.length) && !Engine.hasCompleteZ(object)) mesh = Core.meshObject(cloneForAssumedMesh(object));
        }
        return mesh;
      }
    });
    return record;
  }

  function buildRecords(scene) {
    const records = scene.objects.map((object) => makeRecord(object, false))
      .concat(scene.context_objects.map((object) => makeRecord(object, true)));
    records.forEach((record, index) => { record.index = index; });
    state.allRecords = records;
    state.sourceIndex = null;
    state.byId = new Map(records.map((record) => [record.object.scene_object_id, record]));
    state.buffers = Engine.buildBuffers(records);
    records.forEach((record) => {
      const info = state.buffers.objects[record.index];
      record.bounds = info.bounds;
      record.assumed = info.assumed;
      record.drawable = info.drawable;
    });
    if (state.gl) state.gl.setScene(state.buffers);
    state.stateBytes = new Uint8Array(Math.max(1, Math.ceil(records.length / Engine.STATE_TEXTURE_WIDTH)) * Engine.STATE_TEXTURE_WIDTH * 4);
    state.lastStates = null;
    state.storeyModel = Engine.deriveStoreys(records, facets().storeys || []);
    const order = new Map(state.storeyModel.storeys.map((storey, index) => [storey.id, index]));
    records.forEach((record) => {
      record.storeys = Engine.objectStoreys(record.object, state.storeyModel);
      record.storeyIndex = record.storeys.length ? Math.min(255, order.get(record.storeys[0]) || 0) : 0;
    });
    state.levels = Stage.storeyLevels(state.storeyModel.storeys, records.map((record) => ({
      storeys: record.storeys, family: record.family, top_m: record.bounds ? record.bounds.max[2] : null
    })));
    state.grid = undefined;
    state.sequence = null;
    state.drawingMembers = null;
    if (state.buffers.assumedCount) showShardBanner("假设层高 " + ASSUMED_STOREY_HEIGHT_M.toFixed(1) + " m，非证据");
    return records.slice();
  }

  function loadScript(path) {
    return new Promise((resolve, reject) => {
      document.querySelectorAll("script[data-scene-bundle]").forEach((node) => node.remove());
      const script = document.createElement("script");
      script.src = path;
      script.dataset.sceneBundle = "true";
      script.onload = () => window.CDM_IR_3D_SCENE ? resolve(window.CDM_IR_3D_SCENE) : reject(new Error("scene.data.js 未设置 window.CDM_IR_3D_SCENE"));
      script.onerror = () => reject(new Error(`无法读取场景数据：${path}`));
      document.head.appendChild(script);
    });
  }

  // ------------------------------------------------------------------ events

  function bindEvents() {
    dom.sceneSelect.addEventListener("change", () => {
      hideShardBanner();
      loadScene(dom.sceneSelect.value).catch(showError);
    });
    if (dom.storeySelect) dom.storeySelect.addEventListener("change", onFacetChange);
    if (dom.sectionStorey) dom.sectionStorey.addEventListener("change", onSectionChange);
    if (dom.explodeToggle) dom.explodeToggle.addEventListener("change", onExplodeChange);
    [dom.contextToggle, dom.dimensionToggle, dom.edgeToggle, dom.lightToggle, dom.findingToggle, dom.qaToggle, dom.gridToggle].forEach((box) => {
      if (box) box.addEventListener("change", () => { renderFindingList(); syncStage(); invalidate(); });
    });
    bindStageEvents();
    dom.fitButton.addEventListener("click", () => { state.focusedId = null; fitVisible(); });
    dom.viewPresets.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-view]");
      if (button) setView(button.dataset.view, { animate: true });
    });
    dom.leftToggle.addEventListener("click", () => {
      const narrow = window.matchMedia("(max-width: 820px)").matches;
      dom.workspace.classList.toggle(narrow ? "left-open" : "left-collapsed");
      resizeCanvas();
    });
    if (dom.search) {
      dom.search.addEventListener("input", renderObjectList);
      dom.search.addEventListener("keydown", onSearchKey);
    }
    dom.searchIsolate.addEventListener("click", () => {
      const rows = listedRecords();
      if (!dom.search.value.trim() || !rows.length) return;
      state.isolateIds = new Set(rows.map((record) => record.object.scene_object_id));
      fitVisible();
      updateRuntime();
    });
    dom.isolateClear.addEventListener("click", clearIsolation);
    dom.layerToggles.addEventListener("change", onFamilyToggle);
    dom.storeyToggles.addEventListener("change", onLayerChange);
    if (dom.indicativeToggle) dom.indicativeToggle.addEventListener("change", () => setIndicativeShown(dom.indicativeToggle.checked));
    if (dom.canvasLegend) dom.canvasLegend.addEventListener("click", (event) => {
      if (event.target.closest("[data-indicative-toggle]")) setIndicativeShown(!indicativeShown());
      else if (event.target.closest("[data-legend-look]")) setPalette(state.palette === "structural" ? "category" : "structural");
    });
    document.querySelectorAll("button[data-all]").forEach((button) => button.addEventListener("click", () => {
      const host = button.dataset.all === "family" ? dom.layerToggles : dom.storeyToggles;
      host.querySelectorAll("input[type=checkbox]").forEach((box) => { box.checked = button.dataset.value === "1"; });
      onLayerChange();
    }));
    dom.sectionEnable.addEventListener("change", () => {
      state.section.enabled = dom.sectionEnable.checked;
      dom.sectionControls.classList.toggle("enabled", state.section.enabled);
      updateRuntime();
      invalidate();
    });
    dom.sectionControls.addEventListener("input", onSectionSlider);
    dom.sectionControls.querySelectorAll("button[data-plane]").forEach((button) => button.addEventListener("click", () => cutPlane(Number(button.dataset.plane))));
    dom.sectionReset.addEventListener("click", () => { resetSection(); invalidate(); });
    dom.infoClose.addEventListener("click", () => { state.infoDismissed = true; dom.infoCard.hidden = true; });
    dom.selectionCard.addEventListener("click", onCardClick);
    dom.findingList.addEventListener("click", (event) => {
      const row = event.target.closest("[data-object-id]");
      if (row) focusRecord(row.dataset.objectId);
    });
    bindCanvasEvents();
    window.addEventListener("message", onHostCamera);
    window.addEventListener("resize", resizeCanvas);
    window.addEventListener("keydown", onKeyDown);
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(resizeCanvas).observe(dom.canvas.parentElement);
  }

  // A group header switches every row of its group.
  function onFamilyToggle(event) {
    const head = event && event.target && event.target.dataset ? event.target.dataset.groupToggle : "";
    if (head) {
      dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => {
        if (box.dataset.group === head) box.checked = event.target.checked;
      });
    }
    onLayerChange();
  }

  // A header is ticked when all of its rows are, and half-ticked when only some are.
  function syncGroupHeads() {
    dom.layerToggles.querySelectorAll("input[data-group-toggle]").forEach((head) => {
      const rows = [...dom.layerToggles.querySelectorAll("input[data-family]")].filter((box) => box.dataset.group === head.dataset.groupToggle);
      const on = rows.filter((box) => box.checked).length;
      head.checked = on > 0 && on === rows.length;
      head.indeterminate = on > 0 && on < rows.length;
    });
  }

  function indicativeShown() {
    return !dom.indicativeToggle || dom.indicativeToggle.checked;
  }

  // One switch for every member that is drawn for orientation only and awaits confirmation.
  function setIndicativeShown(shown) {
    if (dom.indicativeToggle) dom.indicativeToggle.checked = Boolean(shown);
    renderLegend();
    renderObjectList();
    updateRuntime();
    updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
    invalidate();
    return indicativeShown();
  }

  function onLayerChange() {
    syncGroupHeads();
    renderObjectList();
    fitVisible();
    syncStage();
    updateRuntime();
    updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
  }

  function onSectionChange() {
    const cut = dom.sectionStorey ? dom.sectionStorey.value : "";
    if (cut && state.wideScope && !state.loadedShards.some((scope) => scope === cut || String(scope).endsWith("+" + cut))) {
      loadWideScope(state.parentScope || "project", { keepFacets: true, storeyHint: cut }).catch(showError);
      return;
    }
    invalidate();
    updateRuntime();
  }

  function onExplodeChange() {
    if (dom.explodeToggle && dom.explodeToggle.checked && state.wideScope && state.loadedShards.length < (facets().storeys || []).length
      && !state.loadedShards.some((scope) => Core.isWideScope(scope))) {
      loadAllStoreyShards().catch(showError);
      return;
    }
    fitVisible();
    updateRuntime();
  }

  // The slider is the gap between storeys; it switches the explosion on when moved off zero.
  function onExplodeRange() {
    const gap = Number(dom.explodeRange.value) || 0;
    const on = gap > 0;
    if (dom.explodeToggle.checked !== on) {
      dom.explodeToggle.checked = on;
      onExplodeChange();
      return;
    }
    syncStates();
    applyFitBounds(visibleBounds());
    updateRuntime();
  }

  function onSearchKey(event) {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const match = listedRecords()[0];
    if (!match) return;
    focusRecord(match.object.scene_object_id);
  }

  function onKeyDown(event) {
    const target = event.target;
    if (target instanceof HTMLElement && (target.tagName === "INPUT" || target.tagName === "SELECT" || target.tagName === "TEXTAREA")) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Escape") {
      if (state.tour || dom.app.classList.contains("present")) stopShow();
      else if (state.grow.active) stopGrowth();
      else if (state.isolateIds) clearIsolation();
      else selectObject(null);
    } else if (event.key === "PageUp" || event.key === "]") {
      event.preventDefault();
      stepStorey(1);
    } else if (event.key === "PageDown" || event.key === "[") {
      event.preventDefault();
      stepStorey(-1);
    } else if (event.key === "Home" || event.key === "0") {
      event.preventDefault();
      goStorey("", { animate: true });
    } else if (event.key === "t" || event.key === "T") {
      setView("top", { animate: true });
    } else if (event.key === " " && state.grow.active && !state.tour) {
      event.preventDefault();
      toggleGrowth();
    } else if (event.key === "f" || event.key === "F") {
      const record = state.byId.get(state.selectedId);
      if (record && record.bounds) applyFitBounds(displayBounds(record), 0.4, true);
      else fitVisible();
    }
  }

  function canvasPoint(event) {
    const rect = dom.canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }

  function pointerDown(event) {
    dom.canvas.setPointerCapture(event.pointerId);
    stopTween();
    if (state.tour && state.tour.playing) pauseTour();
    // Box-select marquee: armed by host command/toolbar, or held Alt as a
    // standalone shortcut. Screen-space rect, applied on pointer-up.
    if (state.boxSelect || event.altKey) {
      const point = canvasPoint(event);
      state.marquee = { pointerId: event.pointerId, x0: point[0], y0: point[1], x1: point[0], y1: point[1] };
      invalidate();
      return;
    }
    state.drag = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      moved: false,
      pan: event.shiftKey || event.button === 1 || event.button === 2
    };
    dom.canvas.classList.add("dragging");
    setHover(null);
  }

  function pointerMove(event) {
    if (state.marquee && state.marquee.pointerId === event.pointerId) {
      const point = canvasPoint(event);
      state.marquee.x1 = point[0];
      state.marquee.y1 = point[1];
      invalidate();
      return;
    }
    if (!state.drag || state.drag.pointerId !== event.pointerId) {
      scheduleHover(canvasPoint(event));
      return;
    }
    const dx = event.clientX - state.drag.lastX;
    const dy = event.clientY - state.drag.lastY;
    state.drag.lastX = event.clientX;
    state.drag.lastY = event.clientY;
    if (Math.hypot(event.clientX - state.drag.x, event.clientY - state.drag.y) > 4) state.drag.moved = true;
    if (state.drag.pan) {
      state.camera.pan[0] += dx;
      state.camera.pan[1] += dy;
    } else {
      state.camera.azimuth -= dx * 0.008;
      state.camera.elevation = clamp(state.camera.elevation + dy * 0.006, -Engine.MAX_ELEVATION, Engine.MAX_ELEVATION);
    }
    invalidate();
  }

  function pointerUp(event) {
    if (state.marquee && state.marquee.pointerId === event.pointerId) {
      const box = state.marquee;
      state.marquee = null;
      if (Math.abs(box.x1 - box.x0) < 4 && Math.abs(box.y1 - box.y0) < 4) {
        hitSelect(event);
      } else {
        applyMarqueeSelection(box);
      }
      invalidate();
      return;
    }
    if (!state.drag || state.drag.pointerId !== event.pointerId) return;
    if (!state.drag.moved) hitSelect(event);
    state.drag = null;
    dom.canvas.classList.remove("dragging");
  }

  function onDoubleClick(event) {
    const point = canvasPoint(event);
    const record = recordAt(point[0], point[1]);
    if (record && record.bounds) applyFitBounds(displayBounds(record), 0.4, true);
    else fitVisible();
  }

  function wheel(event) {
    event.preventDefault();
    stopTween();
    if (state.tour && state.tour.playing) pauseTour();
    const point = canvasPoint(event);
    const size = viewSize();
    const factor = Math.exp(-event.deltaY * 0.001);
    const next = clamp(state.camera.zoom * factor, 0.002, 5000);
    const scale = next / state.camera.zoom;
    // Keep the model point under the pointer where it is.
    const cx = point[0] - size[0] / 2;
    const cy = point[1] - size[1] / 2;
    state.camera.pan[0] = cx - (cx - state.camera.pan[0]) * scale;
    state.camera.pan[1] = cy - (cy - state.camera.pan[1]) * scale;
    state.camera.zoom = next;
    invalidate();
  }

  function onHostCamera(event) {
    if (window.parent && event.source !== window.parent) return;
    const data = event.data;
    if (!data || typeof data !== "object") return;
    if (data.type === "cdm-shower3d-findings") {
      state.hostFindings = Array.isArray(data.findings) ? data.findings : [];
      indexFindings();
      renderFindingList();
      renderSelectionCard();
      invalidate();
      return;
    }
    if (data.type !== "cdm-shower3d-camera") return;
    const action = data.action;
    if (action === "reset") {
      state.focusedId = null;
      state.multiIds = null;
      fitVisible();
      return;
    }
    if (action === "focus") {
      applyFocus(data);
      return;
    }
    if (action === "view") {
      setView(String(data.view || data.preset || ""), { animate: data.animate !== false });
      return;
    }
    if (action === "storey") {
      hostStorey(data);
      return;
    }
    if (action === "tour") {
      if (data.stop) stopShow();
      else startTour();
      return;
    }
    if (action === "grow") {
      if (data.stop) stopGrowth();
      else startGrowth();
      return;
    }
    if (action === "screenshot") {
      exportScreenshot(Number(data.width) || 0);
      return;
    }
    if (action === "select_box") {
      setBoxSelect(Boolean(data.enabled));
      return;
    }
    if (action === "rotate") {
      stopTween();
      state.camera.azimuth -= Number(data.azimuth_delta || 0);
      state.camera.elevation = clamp(
        state.camera.elevation + Number(data.elevation_delta || 0),
        -Engine.MAX_ELEVATION,
        Engine.MAX_ELEVATION
      );
      invalidate();
      return;
    }
    if (action === "zoom") {
      const factor = Number(data.factor);
      if (Number.isFinite(factor) && factor > 0) {
        stopTween();
        const next = clamp(state.camera.zoom * factor, 0.002, 5000);
        const scale = next / state.camera.zoom;
        state.camera.pan[0] *= scale;
        state.camera.pan[1] *= scale;
        state.camera.zoom = next;
        invalidate();
      }
      return;
    }
    if (action === "pan") {
      stopTween();
      state.camera.pan[0] += Number(data.dx || 0);
      state.camera.pan[1] += Number(data.dy || 0);
      invalidate();
    }
  }

  // ------------------------------------------------------------------ picking and selection

  function frameInfo() {
    const size = viewSize();
    return { camera: state.camera, width: size[0], height: size[1], clip: activeClip(), explode: explodeGap() };
  }

  // The record drawn under a canvas point: finding pins first, then the GPU id buffer (or the
  // painter's hit regions in the Canvas 2D fallback).
  function recordAt(x, y) {
    state.hitPin = false;
    for (let index = state.pins.length - 1; index >= 0; index -= 1) {
      const pin = state.pins[index];
      if (Math.hypot(pin.x - x, pin.y - y) <= pin.r + 2) { state.hitPin = true; return pin.record; }
    }
    if (state.mode === "webgl2") {
      syncStates();
      const hit = state.gl.pickAt(frameInfo(), x, y, 2);
      return hit >= 0 ? state.allRecords[hit] || null : null;
    }
    // The painter has no depth buffer: the face in front at the point, worked out from the
    // projected faces; an edge within reach only where no face is under the pointer (members
    // drawn as outlines), so that the edge of a slab does not take a click on the beam beside it.
    const front = Engine.frontFaceAt(state.hitFaces, x, y);
    if (front >= 0) return state.byId.get(state.hitFaces[front].objectId) || null;
    let nearest = null;
    let reach = 6;
    for (let index = state.hitRegions.length - 1; index >= 0; index -= 1) {
      const hit = state.hitRegions[index];
      for (let at = 0; at < hit.segments.length; at += 1) {
        const distance = distanceToSegment([x, y], hit.segments[at][0], hit.segments[at][1]);
        if (distance < reach) { reach = distance; nearest = hit; }
      }
    }
    return nearest ? state.byId.get(nearest.objectId) || null : null;
  }

  function hitSelect(event) {
    const point = canvasPoint(event);
    const record = recordAt(point[0], point[1]);
    // A click on a review pin flies to its member and opens the card.
    if (record && state.hitPin && record.review.length && state.mode === "webgl2") {
      focusRecord(record.object.scene_object_id);
      return;
    }
    selectObject(record ? record.object.scene_object_id : null);
  }

  function scheduleHover(point) {
    state.hoverPoint = point;
    if (state.hoverRaf || state.mode !== "webgl2") return;
    state.hoverRaf = requestAnimationFrame(() => {
      state.hoverRaf = 0;
      if (state.drag || state.marquee || !state.hoverPoint) return;
      const record = recordAt(state.hoverPoint[0], state.hoverPoint[1]);
      setHover(record, state.hoverPoint);
    });
  }

  function setHover(record, point) {
    const id = record ? record.object.scene_object_id : null;
    dom.canvas.classList.toggle("pointing", Boolean(id));
    if (id && point) {
      dom.hoverTip.textContent = Card.titleOf(record.object) + " · " + Card.familyLabel(record.object) + (record.indicative ? " · " + Card.INDICATIVE_TAG : "");
      dom.hoverTip.style.left = Math.min(point[0] + 14, viewSize()[0] - 160) + "px";
      dom.hoverTip.style.top = (point[1] + 16) + "px";
      dom.hoverTip.hidden = false;
    } else {
      dom.hoverTip.hidden = true;
    }
    if (id === state.hoverId) return;
    state.hoverId = id;
    invalidate();
  }

  function pickPayload(record) {
    const object = record.object;
    const payload = { type: "cdm-interactor-pick", scene_object_id: object.scene_object_id };
    if (object.solid_id) payload.solid_id = object.solid_id;
    if (object.building_object_ids) payload.building_object_ids = object.building_object_ids;
    const display = object.display || {};
    if (display.component_id) payload.component_id = display.component_id;
    payload.family = record.family;
    if (display.mark) payload.mark = display.mark;
    return payload;
  }

  function selectObject(id) {
    state.selectedId = id;
    state.multiIds = null;
    state.infoDismissed = false;
    renderObjectList();
    renderSelectionCard();
    invalidate();
    if (!id) {
      // The host must learn the canvas cleared, or its pick chip and ui/state
      // snapshot keep the stale object. Older hosts drop the empty id.
      postToParent({ type: "cdm-interactor-pick", scene_object_id: "" });
      return;
    }
    const record = state.byId.get(id);
    postToParent(record ? pickPayload(record) : { type: "cdm-interactor-pick", scene_object_id: id });
  }

  function findRecordByAnyId(payload) {
    const sceneId = String(payload.scene_object_id || "");
    const buildingId = String(payload.building_object_id || "");
    const componentId = String(payload.component_id || "");
    if (!sceneId && !buildingId && !componentId) return null;
    if (sceneId && state.byId.has(sceneId)) return state.byId.get(sceneId);
    return state.allRecords.find((record) => {
      const object = record.object;
      if (componentId && (object.display || {}).component_id === componentId) return true;
      return Boolean(
        buildingId
        && Array.isArray(object.building_object_ids)
        && object.building_object_ids.indexOf(buildingId) >= 0
      );
    }) || null;
  }

  function resolveSceneId(token) {
    const record = findRecordByAnyId({ scene_object_id: token, building_object_id: token, component_id: token });
    return record ? record.object.scene_object_id : "";
  }

  function applyFocus(payload) {
    const record = findRecordByAnyId(payload || {});
    if (!record) {
      // Empty/unknown target restores the full view (documented recovery path).
      state.focusedId = null;
      state.multiIds = null;
      fitVisible();
      return;
    }
    const id = record.object.scene_object_id;
    state.focusedId = id;
    selectObject(id);
    applyFitBounds(displayBounds(record), 0.4, true);
    updateRuntime();
  }

  // Select a member and bring it into view without dimming the rest.
  function focusRecord(id) {
    const record = state.byId.get(id);
    if (!record) return;
    selectObject(id);
    syncStates();
    if (state.visible.indexOf(record) < 0) {
      showToast("该构件被当前筛选隐藏");
      return;
    }
    if (record.bounds) applyFitBounds(displayBounds(record), 0.35, true);
  }

  function clearIsolation() {
    if (!state.isolateIds) return;
    state.isolateIds = null;
    fitVisible();
    updateRuntime();
  }

  function setBoxSelect(enabled) {
    state.boxSelect = Boolean(enabled);
    state.marquee = null;
    dom.canvas.style.cursor = state.boxSelect ? "crosshair" : "";
    updateRuntime();
    invalidate();
  }

  function applyMarqueeSelection(box) {
    const xmin = Math.min(box.x0, box.x1);
    const xmax = Math.max(box.x0, box.x1);
    const ymin = Math.min(box.y0, box.y1);
    const ymax = Math.max(box.y0, box.y1);
    const hits = [];
    if (state.mode === "webgl2") {
      // What the user can see inside the rectangle: read the ids drawn there.
      syncStates();
      const image = state.gl.pickImage(frameInfo());
      const seen = new Set();
      if (image) {
        const x0 = Math.max(0, Math.floor(xmin));
        const x1 = Math.min(image.width - 1, Math.ceil(xmax));
        const y0 = Math.max(0, Math.floor(ymin));
        const y1 = Math.min(image.height - 1, Math.ceil(ymax));
        for (let y = y0; y <= y1; y += 1) {
          const row = (image.height - 1 - y) * image.width;
          for (let x = x0; x <= x1; x += 1) {
            const at = (row + x) * 4;
            const index = Engine.decodePickColor(image.pixels[at], image.pixels[at + 1], image.pixels[at + 2]);
            if (index >= 0) seen.add(index);
          }
        }
      }
      [...seen].sort((a, b) => a - b).forEach((index) => {
        const record = state.allRecords[index];
        if (record && !record.context) hits.push(record.object);
      });
    } else {
      visibleRecords().forEach((record) => {
        if (record.context) return;
        const points = (record.mesh && record.mesh.points) || [];
        const inside = points.some((point) => {
          const projected = project(displayPoint(point, record.object));
          return projected[0] >= xmin && projected[0] <= xmax && projected[1] >= ymin && projected[1] <= ymax;
        });
        if (inside) hits.push(record.object);
      });
    }
    const sceneIds = hits.map((object) => object.scene_object_id);
    const buildingIds = [];
    hits.forEach((object) => {
      (object.building_object_ids || []).forEach((id) => {
        if (buildingIds.indexOf(id) < 0) buildingIds.push(id);
      });
    });
    state.multiIds = sceneIds.length ? new Set(sceneIds) : null;
    state.focusedId = null;
    state.selectedId = sceneIds[0] || null;
    state.infoDismissed = false;
    renderObjectList();
    renderSelectionCard();
    updateRuntime();
    // Reuse the pick channel: multi=true marks a marquee result. The first
    // scene_object_id keeps older hosts (single-pick contract) working.
    postToParent({
      type: "cdm-interactor-pick",
      multi: true,
      scene_object_id: sceneIds[0] || "",
      scene_object_ids: sceneIds,
      building_object_ids: buildingIds
    });
  }

  // ------------------------------------------------------------------ view and filters

  function viewSize() {
    return [dom.canvas.clientWidth || 1, dom.canvas.clientHeight || 1];
  }

  function resizeCanvas() {
    const rect = dom.canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(1, Math.round(rect.width * dpr));
    const height = Math.max(1, Math.round(rect.height * dpr));
    if (state.mode === "webgl2") {
      state.gl.resize(rect.width, rect.height, dpr * state.quality.scale);
      if (dom.overlay.width !== width || dom.overlay.height !== height) {
        dom.overlay.width = width;
        dom.overlay.height = height;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    } else if (dom.canvas.width !== width || dom.canvas.height !== height) {
      dom.canvas.width = width;
      dom.canvas.height = height;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    if (state.pendingFit && rect.width >= 8 && rect.height >= 8 && state.scene) {
      const fill = state.pendingFit.fill;
      state.pendingFit = null;
      applyFitBounds(visibleBounds(), fill);
      return;
    }
    render();
  }

  // One row per (layer group, family) in the scene. A group of several families (主体结构, 基础)
  // gets a header that switches all of its rows; a group that is one family (楼梯, 后浇带) is
  // one row. A member is grouped by its display.layer_group, or by its family without one.
  function renderFamilyToggles() {
    const counts = new Map();
    state.allRecords.forEach((record) => counts.set(record.filterKey, (counts.get(record.filterKey) || 0) + 1));
    const previous = new Map([...dom.layerToggles.querySelectorAll("input[data-family]")].map((box) => [box.dataset.group + "/" + box.dataset.family, box.checked]));
    const allowed = state.urlLayers && state.urlLayers.length ? new Set(state.urlLayers) : null;
    const blocks = [];
    Card.GROUPS.forEach((group) => {
      const families = Card.FAMILIES.filter((family) => counts.has(group.id + "/" + family.id));
      if (!families.length) return;
      const headed = families.length > 1 || families[0].label !== group.label;
      const rows = families.map((family) => {
        const key = group.id + "/" + family.id;
        const layer = family.group === group.id ? family.layer : (group.layer || family.layer);
        let checked = previous.has(key) ? previous.get(key) : true;
        if (allowed && !previous.has(key)) checked = allowed.has(layer);
        const id = family.group === group.id ? family.id : group.id + "-" + family.id;
        return `<label class="check-row${headed ? " in-group" : ""}"><input id="layer-${attr(id)}" type="checkbox" data-family="${attr(family.id)}" data-group="${attr(group.id)}" data-layer="${attr(layer)}"${checked ? " checked" : ""}>
        <i class="chip" style="--chip:${family.color}"></i><span>${html(family.label)}</span><span class="count">${counts.get(key)}</span></label>`;
      });
      if (headed) {
        const total = families.reduce((sum, family) => sum + counts.get(group.id + "/" + family.id), 0);
        rows.unshift(`<label class="check-row group-head"><input type="checkbox" data-group-toggle="${attr(group.id)}" checked><span>${html(group.label)}</span><span class="count">${total}</span></label>`);
      }
      blocks.push(rows.join(""));
    });
    dom.layerToggles.innerHTML = blocks.join("") || '<p class="empty">场景中没有构件。</p>';
    syncGroupHeads();
  }

  // The legend on the canvas: the families in the scene by colour, and the switch for the
  // indicative members. It is what a screenshot carries when the side panel is closed.
  function renderLegend() {
    const indicative = state.allRecords.filter((record) => record.indicative && !record.context).length;
    const shown = indicativeShown();
    if (dom.indicativeRow) dom.indicativeRow.hidden = !indicative;
    if (dom.indicativeCount) dom.indicativeCount.textContent = indicative ? String(indicative) : "";
    if (!dom.canvasLegend) return;
    const present = new Set(state.allRecords.map((record) => record.family));
    const items = Card.FAMILIES.filter((family) => present.has(family.id)).map((family) =>
      `<span class="legend-item" data-legend-family="${attr(family.id)}"><i class="chip" style="--chip:${familyColor(family)}"></i>${html(family.label)}</span>`);
    if (indicative) {
      items.push(`<button type="button" class="legend-item legend-indicative" data-indicative-toggle aria-pressed="${shown}" title="${shown ? "隐藏" : "显示"}示意构件：图上依据不足，按说明示意画出，待确认">
        <i class="swatch indicative"></i>${html(Card.INDICATIVE_TAG)}<span class="count">${indicative}</span><em>${shown ? "显示中" : "已隐藏"}</em></button>`);
    }
    // the palette switch, where a screenshot's reader looks for what the colours mean
    if (state.mode === "webgl2" && items.length) {
      items.push(`<button type="button" class="legend-look" data-legend-look title="在结构真实感与分类着色之间切换">${state.palette === "structural" ? "分类着色" : "结构真实感"}</button>`);
    }
    dom.canvasLegend.innerHTML = items.join("");
    dom.canvasLegend.hidden = !items.length || dom.canvasLegend.dataset.off === "1";
  }

  function renderStoreyToggles() {
    const model = state.storeyModel;
    const counts = new Map();
    let loose = 0;
    state.allRecords.forEach((record) => {
      if (!record.storeys.length) loose += 1;
      record.storeys.forEach((id) => counts.set(id, (counts.get(id) || 0) + 1));
    });
    if (!model.storeys.length) {
      dom.storeyToggles.innerHTML = '<p class="empty">场景没有楼层信息。</p>';
      return;
    }
    const rows = model.storeys.slice().reverse().filter((storey) => counts.has(storey.id)).map((storey) =>
      `<label class="check-row storey"><input type="checkbox" class="storey-box" data-storey="${attr(storey.id)}" checked><span>${html(storey.label)}</span><span class="count">${counts.get(storey.id)}</span></label>`);
    if (loose) rows.push(`<label class="check-row storey"><input type="checkbox" class="storey-box" data-storey="${NO_STOREY}" checked><span>未分层</span><span class="count">${loose}</span></label>`);
    dom.storeyToggles.innerHTML = rows.join("");
  }

  function readFilters() {
    const families = new Set();
    let anyFamilyBox = false;
    dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => {
      anyFamilyBox = true;
      if (box.checked) families.add(box.dataset.group + "/" + box.dataset.family);
    });
    const storeyBoxes = [...dom.storeyToggles.querySelectorAll("input.storey-box")];
    const checked = storeyBoxes.filter((box) => box.checked).map((box) => box.dataset.storey);
    const disciplineBoxes = [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")];
    const disciplines = disciplineBoxes.filter((box) => box.checked).map((box) => box.value);
    return {
      families: anyFamilyBox ? families : null,
      storeys: storeyBoxes.length && checked.length < storeyBoxes.length ? new Set(checked) : null,
      disciplines: disciplineBoxes.length && disciplines.length < disciplineBoxes.length ? new Set(disciplines) : null,
      noDiscipline: disciplineBoxes.length > 0 && disciplines.length === 0,
      context: dom.contextToggle.checked,
      indicative: indicativeShown(),
      cut: dom.sectionStorey ? dom.sectionStorey.value : ""
    };
  }

  function distantHides(object) {
    if (state.mode === "webgl2") return false;
    if (state.camera.zoom >= Core.DISTANT_ZOOM) return false;
    const layer = Core.layerId(object && object.solid_type);
    return layer === "slabs" || layer === "openings";
  }

  function recordShown(record, filters) {
    if (record.context && !filters.context) return false;
    if (filters.families && !filters.families.has(record.filterKey)) return false;
    if (record.indicative && !filters.indicative) return false;
    if (filters.noDiscipline) return false;
    if (filters.disciplines && !filters.disciplines.has(record.object.discipline)) return false;
    if (filters.cut && !Core.objectOnStorey(record.object, filters.cut)) return false;
    if (filters.storeys) {
      if (record.storeys.length) {
        if (!record.storeys.some((id) => filters.storeys.has(id))) return false;
      } else if (!filters.storeys.has(NO_STOREY)) return false;
    }
    if (state.isolateIds && !state.isolateIds.has(record.object.scene_object_id)) return false;
    if (distantHides(record.object)) return false;
    return true;
  }

  function visibleRecords() {
    const filters = readFilters();
    return state.records.filter((record) => recordShown(record, filters));
  }

  const INDICATIVE_ALPHA = 118;
  // The builder's basis codes in words; an unknown one is shown as written.
  const INDICATIVE_BASIS = {
    architectural_note_vs_column_plan_title: "板图标的是建筑标高，结构标高按柱平面图图名取",
    level_alias_by_column_schedule_title: "标高名按柱图图名对应",
    landing_thickness_not_drawn: "平台板厚图上未写"
  };

  function alphaFor(record, visual) {
    if (state.focusedId && record.object.scene_object_id !== state.focusedId) return 24;
    if (record.context || visual === "context") return 70;
    // Indicative members stay see-through whatever else they are; the hatch marks them.
    if (record.indicative) return INDICATIVE_ALPHA;
    if (visual === "void") return 90;
    if (record.lead) return 96;
    if (record.assumed || visual === "omitted" || visual === "outline") return 84;
    return 255;
  }

  // Per-object flags and alpha for the renderer; uploaded only when something changed.
  function syncStates() {
    const filters = readFilters();
    const visible = state.records.filter((record) => recordShown(record, filters));
    state.visible = visible;
    state.ghosts = ghostRecords(filters, visible);
    if (state.mode !== "webgl2" || !state.stateBytes) return visible;
    const bytes = state.stateBytes;
    bytes.fill(0);
    const showFindings = dom.findingToggle.checked;
    const showAssembly = showFindings && qaMode();
    const multi = state.multiIds;
    const growing = state.grow.active && state.grow.t < 1 ? growthSequence() : null;
    const clock = state.grow.t;
    const fade = state.fade;
    visible.forEach((record) => {
      if (!record.drawable) return;
      const id = record.object.scene_object_id;
      let flags = FLAG.VISIBLE;
      let alpha = alphaFor(record, Core.visualState(record.object, record.context));
      if (growing) {
        // not placed yet; or settling into place
        const since = clock - growing.at[record.index];
        if (since < 0) return;
        if (since < GROW.window) {
          flags |= FLAG.FRESH;
          alpha = Math.min(alpha, Math.max(6, Math.round(since / GROW.window * 250)));
        }
      }
      if (fade && record.storeys.indexOf(fade.storey) < 0) {
        if (fade.alpha <= 0) return;
        alpha = Math.min(alpha, fade.alpha);
      }
      if (id === state.selectedId) flags |= FLAG.SELECTED;
      if (multi && multi.has(id)) flags |= FLAG.MULTI;
      if (id === state.hoverId) flags |= FLAG.HOVER;
      if (showFindings && record.review.length) flags |= FLAG.REVIEW;
      if (showAssembly && record.assembly.length) flags |= FLAG.ASSEMBLY;
      const at = record.index * 4;
      bytes[at] = flags;
      bytes[at + 1] = alpha;
      bytes[at + 2] = record.storeyIndex;
      bytes[at + 3] = record.style;
    });
    state.ghosts.forEach((record) => {
      const at = record.index * 4;
      bytes[at] = FLAG.VISIBLE | FLAG.GHOST;
      bytes[at + 1] = GHOST_ALPHA;
      bytes[at + 2] = record.storeyIndex;
      bytes[at + 3] = record.style & ~1;
    });
    const last = state.lastStates;
    let changed = !last || last.length !== bytes.length;
    if (!changed) {
      for (let index = 0; index < bytes.length; index += 1) {
        if (last[index] !== bytes[index]) { changed = true; break; }
      }
    }
    if (changed) {
      state.gl.setStates(bytes);
      state.lastStates = bytes.slice();
    }
    return visible;
  }

  function syncColors() {
    if (state.mode !== "webgl2" || !state.buffers) return;
    const colors = new Uint8Array(state.stateBytes.length);
    state.allRecords.forEach((record) => {
      const visual = Core.visualState(record.object, record.context);
      const rgb = Card.hexToRgb(colorFor(record.object, visual));
      const at = record.index * 4;
      colors[at] = rgb[0];
      colors[at + 1] = rgb[1];
      colors[at + 2] = rgb[2];
      colors[at + 3] = 255;
    });
    state.gl.setColors(colors);
  }

  function applyLodBudget() {
    if (state.mode === "webgl2") {
      state.lod = { hide_slabs: false, degrade: false, banner: null };
      if (!state.buffers.assumedCount) {
        if (state.loadedShards.length && state.wideScope) showShardBanner("已载 " + state.loadedShards.join("、"));
        else hideShardBanner();
      }
      return;
    }
    const objects = state.records.filter((record) => !record.context).length;
    const faces = state.buffers ? state.buffers.triangleCount / 2 : 0;
    const decision = Core.lodDecision({ objects: objects, faces: faces, zoom: state.camera.zoom });
    state.lod = decision;
    if (decision.hide_slabs) {
      dom.layerToggles.querySelectorAll('input[data-layer="slabs"]').forEach((box) => { box.checked = false; });
    }
    if (decision.banner) showShardBanner(decision.banner + "（Canvas 2D 回退渲染）");
    else if (state.loadedShards.length) {
      showShardBanner("首屏已载 " + state.loadedShards.join("、"));
    }
  }

  // Metres between storeys of the exploded view: the slider's value while the switch is on
  // (the guided tour drives it itself).
  function explodeGap() {
    if (state.explodeOverride != null) return state.explodeOverride;
    if (!(dom.explodeToggle && dom.explodeToggle.checked)) return 0;
    const gap = dom.explodeRange ? Number(dom.explodeRange.value) : NaN;
    return gap > 0 ? gap : Core.EXPLODE_GAP_M;
  }

  function displayBounds(record) {
    const bounds = record.bounds;
    const gap = explodeGap();
    if (!bounds || !gap) return bounds;
    const dz = record.storeyIndex * gap;
    return { min: [bounds.min[0], bounds.min[1], bounds.min[2] + dz], max: [bounds.max[0], bounds.max[1], bounds.max[2] + dz] };
  }

  function visibleBounds() {
    const merged = Engine.mergeBounds(state.visible.map(displayBounds));
    const clip = activeClip();
    if (!merged || !clip) return merged;
    const min = [0, 1, 2].map((axis) => Math.max(merged.min[axis], clip.min[axis]));
    const max = [0, 1, 2].map((axis) => Math.min(merged.max[axis], clip.max[axis]));
    return min.every((value, axis) => value < max[axis]) ? { min: min, max: max } : merged;
  }

  function updateRuntime() {
    const payload = {
      viewer_version: VIEWER_VERSION,
      renderer: state.mode,
      loaded_shards: state.loadedShards.slice(),
      object_count: state.records.filter((record) => !record.context).length,
      face_count: state.buffers ? state.buffers.triangleCount : 0,
      lod: state.lod,
      wide_scope: state.wideScope,
      parent_scope: state.parentScope,
      section_storey: dom.sectionStorey ? dom.sectionStorey.value : "",
      section_box: state.section.enabled ? { min: state.section.min.slice(), max: state.section.max.slice() } : null,
      explode: Boolean(dom.explodeToggle && dom.explodeToggle.checked),
      explode_gap_m: explodeGap(),
      storey: currentStorey() || "",
      storey_mode: storeyMode(),
      look: state.palette,
      effects: effectsOn(),
      growth: state.grow.active ? state.grow.t : null,
      tour: state.tour ? state.tour.t : null,
      focused_id: state.focusedId,
      box_select: state.boxSelect,
      multi_count: state.multiIds ? state.multiIds.size : 0,
      isolated: state.isolateIds ? state.isolateIds.size : 0,
      ready_ms: state.timings.ready_ms,
      build_ms: state.timings.build_ms
    };
    window.CDM_IR_3D_RUNTIME = payload;
    return payload;
  }

  function listedRecords() {
    const query = dom.search ? dom.search.value : "";
    return state.records.filter((record) => Card.matchesSearch(record.object, query));
  }

  // What the open info card covers of the viewport, so that a fitted view is not put under it.
  // A card that takes most of the width (a narrow window) is not allowed for: nothing would fit.
  function viewInset() {
    if (!dom.infoCard || dom.infoCard.hidden) return null;
    const size = viewSize();
    const card = dom.infoCard.getBoundingClientRect();
    const canvas = dom.canvas.getBoundingClientRect();
    if (!card.width || !card.height) return null;
    const right = Math.min(size[0], Math.max(0, canvas.right - card.left));
    if (right <= 0 || size[0] - right < Math.max(220, size[0] * 0.4)) return null;
    return { right: right };
  }

  function applyFitBounds(bounds, fill, animate, duration) {
    const size = viewSize();
    // A host may point the viewer at a storey while its frame is still hidden: there is no view
    // to fit into yet, so the fit waits for the first real size (resizeCanvas).
    state.pendingFit = size[0] < 8 || size[1] < 8 ? { fill: fill } : null;
    if (state.pendingFit) return;
    const next = Engine.fitCamera(state.camera, bounds, size[0], size[1], fill, viewInset());
    if (animate && state.mode === "webgl2") {
      tweenCamera(next, duration);
      return;
    }
    stopTween();
    state.camera.target = next.target;
    state.camera.zoom = next.zoom;
    state.camera.pan = next.pan;
    render();
  }

  function fitVisible() {
    if (!state.scene) return;
    syncStates();
    applyFitBounds(visibleBounds());
  }

  function setView(name, options) {
    const preset = Engine.VIEW_PRESETS[name];
    if (!preset) return false;
    syncStates();
    const size = viewSize();
    const aimed = Engine.fitCamera(
      { azimuth: preset.azimuth, elevation: preset.elevation, target: state.camera.target, zoom: state.camera.zoom, pan: [0, 0] },
      visibleBounds(), size[0], size[1], null, viewInset()
    );
    dom.viewPresets.querySelectorAll("button[data-view]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.view === name)));
    if (options && options.animate && state.mode === "webgl2") {
      tweenCamera(aimed);
    } else {
      stopTween();
      Object.assign(state.camera, aimed);
      render();
    }
    return true;
  }

  function stopTween() {
    state.tween = null;
  }

  // Short eased move between two cameras; the angle takes the shorter way round.
  function tweenCamera(next, duration) {
    const from = { azimuth: state.camera.azimuth, elevation: state.camera.elevation, target: state.camera.target.slice(), zoom: state.camera.zoom, pan: state.camera.pan.slice() };
    let turn = (next.azimuth - from.azimuth) % (Math.PI * 2);
    if (turn > Math.PI) turn -= Math.PI * 2;
    if (turn < -Math.PI) turn += Math.PI * 2;
    const tween = { started: performance.now(), duration: duration || 320 };
    state.tween = tween;
    const step = (now) => {
      if (state.tween !== tween) return;
      const t = Math.min(1, (now - tween.started) / tween.duration);
      const k = t * t * (3 - 2 * t);
      state.camera.azimuth = from.azimuth + turn * k;
      state.camera.elevation = from.elevation + (next.elevation - from.elevation) * k;
      state.camera.zoom = Math.exp(Math.log(from.zoom) + (Math.log(next.zoom) - Math.log(from.zoom)) * k);
      state.camera.target = from.target.map((value, axis) => value + (next.target[axis] - value) * k);
      state.camera.pan = from.pan.map((value, axis) => value + (next.pan[axis] - value) * k);
      drawFrame();
      if (t < 1) requestAnimationFrame(step);
      else { state.camera.azimuth = next.azimuth; state.tween = null; }
    };
    requestAnimationFrame(step);
  }

  // ------------------------------------------------------------------ section box

  function activeClip() {
    return state.section.enabled && state.section.bounds ? { min: state.section.min, max: state.section.max } : null;
  }

  function resetSection() {
    const bounds = state.buffers && state.buffers.bounds;
    if (!bounds) {
      state.section.bounds = null;
      return;
    }
    const pad = 0.25;
    state.section.bounds = { min: bounds.min.map((value) => value - pad), max: bounds.max.map((value) => value + pad) };
    state.section.min = state.section.bounds.min.slice();
    state.section.max = state.section.bounds.max.slice();
    dom.sectionControls.querySelectorAll(".section-axis").forEach((row) => {
      row.querySelector('[data-end="min"]').value = 0;
      row.querySelector('[data-end="max"]').value = 1000;
    });
    describeSection();
  }

  function describeSection() {
    const bounds = state.section.bounds;
    dom.sectionControls.querySelectorAll(".section-axis").forEach((row) => {
      const axis = Number(row.dataset.axis);
      row.querySelector("output").textContent = bounds
        ? state.section.min[axis].toFixed(2) + " … " + state.section.max[axis].toFixed(2) + " m"
        : "";
    });
  }

  function onSectionSlider(event) {
    const input = event.target;
    const row = input.closest(".section-axis");
    const bounds = state.section.bounds;
    if (!row || !bounds) return;
    const axis = Number(row.dataset.axis);
    const low = row.querySelector('[data-end="min"]');
    const high = row.querySelector('[data-end="max"]');
    if (Number(low.value) > Number(high.value) - 2) {
      if (input === low) low.value = Number(high.value) - 2;
      else high.value = Number(low.value) + 2;
    }
    const span = bounds.max[axis] - bounds.min[axis];
    state.section.min[axis] = bounds.min[axis] + span * Number(low.value) / 1000;
    state.section.max[axis] = bounds.min[axis] + span * Number(high.value) / 1000;
    if (!state.section.enabled) {
      state.section.enabled = true;
      dom.sectionEnable.checked = true;
      dom.sectionControls.classList.add("enabled");
    }
    describeSection();
    updateRuntime();
    invalidate();
  }

  // One cutting plane: keep the half of the model below / behind the middle of the chosen axis.
  function cutPlane(axis) {
    const bounds = state.section.bounds;
    if (!bounds) return;
    resetSection();
    const row = dom.sectionControls.querySelector(`.section-axis[data-axis="${axis}"]`);
    const selected = state.byId.get(state.selectedId);
    let at = 500;
    if (selected && selected.bounds) {
      const centre = (selected.bounds.min[axis] + selected.bounds.max[axis]) / 2;
      at = Math.round((centre - bounds.min[axis]) / (bounds.max[axis] - bounds.min[axis]) * 1000);
    }
    row.querySelector('[data-end="max"]').value = clamp(at, 2, 1000);
    onSectionSlider({ target: row.querySelector('[data-end="max"]') });
  }

  // ------------------------------------------------------------------ findings

  // Review findings and assembly issues per record: from the object's own display fields, from
  // an optional scene-level list, and from what the host posted.
  // Scene objects by the (drawing, CAD handle) they were read from: how a finding that cites
  // drawing entities finds its members. Built once per scene, on the first such finding.
  function membersBySource(key) {
    if (!state.sourceIndex) {
      const index = new Map();
      state.allRecords.forEach((record) => {
        Card.sourceKeys(record.object).forEach((sourceKey) => {
          if (!index.has(sourceKey)) index.set(sourceKey, []);
          index.get(sourceKey).push(record.object.scene_object_id);
        });
      });
      state.sourceIndex = index;
    }
    return state.sourceIndex.get(key);
  }

  function indexFindings() {
    const sceneLevel = Card.indexFindings((state.scene && state.scene.review_findings) || [], resolveSceneId, membersBySource);
    const hostLevel = Card.indexFindings(state.hostFindings, resolveSceneId, membersBySource);
    state.allRecords.forEach((record) => {
      const id = record.object.scene_object_id;
      const extra = (sceneLevel.get(id) || []).concat(hostLevel.get(id) || []);
      record.extraFindings = extra;
      const findings = Card.findingsOf(record.object, extra);
      record.review = findings.filter((item) => item.kind === "review");
      record.assembly = findings.filter((item) => item.kind === "assembly");
    });
  }

  function renderFindingList() {
    const rows = [];
    let review = 0;
    let assembly = 0;
    state.allRecords.forEach((record) => {
      review += record.review.length;
      assembly += record.assembly.length;
      record.review.forEach((finding) => rows.push({ record: record, finding: finding }));
    });
    state.allRecords.forEach((record) => record.assembly.forEach((finding) => rows.push({ record: record, finding: finding })));
    dom.findingCount.textContent = review || assembly ? `审查 ${review} · 组装 ${assembly}` : "";
    if (!rows.length) {
      dom.findingList.innerHTML = '<p class="empty">场景包没有问题引用；宿主可用 cdm-shower3d-findings 消息注入。</p>';
      return;
    }
    const shown = rows.slice(0, LIST_LIMIT);
    dom.findingList.innerHTML = shown.map((row) =>
      `<button type="button" class="finding-row ${row.finding.kind === "assembly" ? "assembly" : ""}" data-object-id="${attr(row.record.object.scene_object_id)}">
        ${html(row.finding.title)}<small>${html(Card.titleOf(row.record.object))}${row.finding.code ? " · " + html(row.finding.code) : ""}${row.finding.severity ? " · " + html(row.finding.severity) : ""}</small></button>`
    ).join("") + (rows.length > shown.length ? `<p class="empty">另有 ${rows.length - shown.length} 条未列出。</p>` : "");
  }

  // ------------------------------------------------------------------ drawing

  function invalidate() {
    if (state.raf) return;
    state.raf = requestAnimationFrame(() => {
      state.raf = 0;
      drawFrame();
    });
  }

  // Synchronous draw. UI code calls invalidate(); QA hooks and resize call this directly.
  function render() {
    drawFrame();
  }

  function drawFrame() {
    const now = performance.now();
    const gap = now - state.frames.last;
    state.frames.last = now;
    if (gap < 200) {
      state.frames.samples.push(gap);
      if (state.frames.samples.length > 40) state.frames.samples.shift();
    } else {
      state.frames.samples.length = 0;
    }
    if (state.mode === "webgl2") {
      try {
        adaptQuality(gap);
        drawWebgl();
      } catch (error) {
        degradeToCanvas2d(error);
        return;
      }
    } else {
      render2d();
    }
    updateHud();
  }

  // Cost of the moving picture. While the camera moves, a software GL (no GPU) leaves the edge
  // lines out, and a GPU that cannot hold about 35 fps draws at a lower resolution; as soon as
  // the view rests the frame is redrawn sharp. Repaints that do not move the camera stay sharp.
  const RENDER_SCALES = [1, 0.75, 0.5, 0.35];

  function adaptQuality(gap) {
    const quality = state.quality;
    const camera = state.camera;
    const key = [camera.azimuth, camera.elevation, camera.zoom, camera.pan[0], camera.pan[1], camera.target[0], camera.target[1], camera.target[2]].join(",");
    const moved = key !== quality.camera;
    quality.camera = key;
    if (quality.locked) return;
    clearTimeout(quality.timer);
    if (!moved) {
      quality.moving = false;
      setRenderScale(1);
      return;
    }
    quality.moving = true;
    quality.timer = setTimeout(invalidate, 220);
    // Reallocating a software drawing buffer costs more than the smaller picture saves.
    if (state.gl.info && state.gl.info.software || quality.frozen) return;
    if (gap <= 250) {
      // Runs of slow or fast frames, not single ones: a pause or a hitch is not a slow renderer.
      quality.slow = gap > 29 ? quality.slow + 1 : 0;
      quality.fast = gap < 18.5 ? quality.fast + 1 : 0;
      quality.pace = quality.pace ? quality.pace * 0.7 + gap * 0.3 : gap;
      if (quality.check > 0) {
        quality.check -= 1;
        // A smaller picture that is no faster means the display, not the GPU, sets the pace.
        if (quality.check === 0 && quality.pace > quality.before * 0.85) {
          quality.level = 0;
          quality.frozen = true;
        }
      } else if (quality.slow >= 5 && quality.level < RENDER_SCALES.length - 1) {
        quality.failed = Math.max(quality.failed, quality.level);
        quality.before = quality.pace;
        quality.level += 1;
        quality.check = 8;
        quality.slow = 0;
        quality.pace = 0;
      } else if (quality.fast >= 90 && quality.level - 1 > quality.failed) {
        quality.level -= 1;
        quality.fast = 0;
        quality.pace = 0;
      }
    }
    setRenderScale(RENDER_SCALES[quality.level]);
  }

  function setRenderScale(scale) {
    if (state.quality.scale === scale) return;
    state.quality.scale = scale;
    const rect = dom.canvas.getBoundingClientRect();
    state.gl.resize(rect.width, rect.height, Math.min(window.devicePixelRatio || 1, 2) * scale);
  }

  function drawWebgl() {
    const size = viewSize();
    // A software GL does everything on the CPU: while the camera moves it draws a quarter of the
    // pixels (half the resolution each way) without edge lines, and the full picture once the
    // view rests.
    const softwareMoving = Boolean(state.quality.moving && state.gl.info.software);
    syncStates();
    const selected = [];
    const review = [];
    if (state.scene) {
      const chosen = state.byId.get(state.selectedId);
      if (chosen && state.visible.indexOf(chosen) >= 0) selected.push(chosen.index);
      if (state.multiIds) state.multiIds.forEach((id) => { const record = state.byId.get(id); if (record && record !== chosen) selected.push(record.index); });
      if (dom.findingToggle.checked) state.visible.forEach((record) => { if (record.review.length && placed(record)) review.push(record.index); });
    }
    const sky = skyLook();
    const hovered = sky && state.hoverId && state.hoverId !== state.selectedId ? state.byId.get(state.hoverId) : null;
    state.gl.render({
      camera: state.camera,
      width: size[0],
      height: size[1],
      clip: activeClip(),
      edges: dom.edgeToggle.checked && !softwareMoving,
      offscreen: softwareMoving ? state.quality.softScale : 0,
      lighting: dom.lightToggle.checked,
      findingTint: dom.findingToggle.checked ? 0.55 : 0,
      explode: explodeGap(),
      selected: selected,
      review: review,
      look: sky ? "structural" : "classic",
      sunDir: sky ? SUN_STRUCTURAL : null,
      edgeAlpha: sky ? 0.5 : 1,
      hover: hovered ? [hovered.index] : null,
      hoverColor: [0.10, 0.42, 0.95, 0.95],
      selectedColor: sky ? [1.0, 0.56, 0.04, 1.0] : null,
      glow: sky,
      fx: effectsFrame()
    });
    // Without a GPU the overlay is painted on the CPU as well. While the camera moves it keeps
    // the review pins and leaves the hundreds of assembly dots until the view rests
    // (softOverlay "review"); true paints everything, false leaves the overlay empty.
    // pinsPartial: the markers on screen (and the ones a click can hit) are not all of them.
    if (softwareMoving && !state.quality.softOverlay && !state.marquee) {
      if (!state.overlayStale) { ctx.clearRect(0, 0, size[0], size[1]); state.overlayStale = true; }
      state.pins = [];
      state.pinsPartial = true;
      return;
    }
    state.overlayStale = false;
    state.pinsPartial = softwareMoving && state.quality.softOverlay === "review";
    ctx.clearRect(0, 0, size[0], size[1]);
    if (!state.scene) return;
    if (!softwareMoving) drawGridAndLevels();
    drawPins(state.pinsPartial);
    drawDimensions();
    drawAxes(size[0], size[1]);
    drawMarquee();
  }

  function updateHud() {
    if (!dom.hud) return;
    const samples = state.frames.samples;
    let fps = "";
    if (samples.length >= 5) {
      const mean = samples.reduce((sum, value) => sum + value, 0) / samples.length;
      state.frames.fps = 1000 / mean;
      fps = " · " + Math.round(state.frames.fps) + " fps";
    }
    if (!state.scene) { dom.hud.textContent = ""; return; }
    if (state.mode === "webgl2") {
      const stats = state.gl.stats;
      dom.hud.textContent = `WebGL2 · ${state.visible.length}/${state.allRecords.length} 构件 · ${Math.round(stats.triangles / 100) / 10}k 三角面 · 块 ${stats.chunks_drawn}/${stats.chunks_total} · 绘制调用 ${stats.draw_calls}${fps}`;
    } else {
      dom.hud.textContent = `Canvas 2D 回退${state.glError ? "（WebGL 不可用）" : ""} · ${state.visible.length}/${state.allRecords.length} 构件${fps}`;
    }
  }

  // Markers over members. A review finding is a red pin with its count and a short label; a
  // click on it flies to the member and opens its card. An assembly issue (a level the builder
  // could not resolve, say) is a small amber dot, drawn in the quality-check mode only, so that
  // hundreds of them do not bury the model or the review findings.
  function drawPins(reviewOnly) {
    state.pins = [];
    if (!dom.findingToggle.checked) return;
    const dots = !reviewOnly && qaMode();
    const marked = state.visible.filter((record) => record.bounds && (record.review.length || dots && record.assembly.length) && placed(record) && !fadedOut(record));
    if (!marked.length) return;
    marked.sort((a, b) => b.review.length - a.review.length);
    const clip = activeClip();
    const labels = [];
    const size = viewSize();
    // Review pins are drawn last so that they stay on top and are picked first.
    marked.slice(0, PIN_LIMIT).reverse().forEach((record) => {
      const bounds = displayBounds(record);
      const top = [(bounds.min[0] + bounds.max[0]) / 2, (bounds.min[1] + bounds.max[1]) / 2, bounds.max[2]];
      if (clip && [0, 1, 2].some((axis) => top[axis] < clip.min[axis] || top[axis] > clip.max[axis])) return;
      const point = project(top);
      const review = record.review.length > 0;
      const x = point[0];
      ctx.save();
      if (!review) {
        ctx.fillStyle = COLORS.assembly;
        ctx.strokeStyle = "rgba(11, 17, 27, 0.85)";
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(x, point[1], 3, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.restore();
        state.pins.push({ x: x, y: point[1], r: 3, record: record, kind: "assembly" });
        return;
      }
      const y = point[1] - 16;
      ctx.strokeStyle = COLORS.review;
      ctx.fillStyle = COLORS.review;
      ctx.lineWidth = 1.6;
      ctx.beginPath(); ctx.moveTo(point[0], point[1]); ctx.lineTo(x, y + 6); ctx.stroke();
      ctx.beginPath(); ctx.arc(point[0], point[1], 2.2, 0, Math.PI * 2); ctx.fill();
      // the soft glow under the pin is a blur: not where the page is composited in software
      if (state.gl && state.gl.info.effects) {
        ctx.shadowColor = "rgba(120, 10, 14, .45)";
        ctx.shadowBlur = 6;
      }
      ctx.beginPath(); ctx.arc(x, y, 8, 0, Math.PI * 2); ctx.fill();
      ctx.shadowBlur = 0;
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = "#fff";
      ctx.stroke();
      ctx.fillStyle = "#fff";
      ctx.font = "700 10px ui-monospace, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(record.review.length > 1 ? String(Math.min(record.review.length, 9)) : "!", x, y + 0.5);
      // The label beside the pin: left out where it would cover another one. It takes no clicks.
      if (!reviewOnly && x > -40 && x < size[0] + 40 && y > -20 && y < size[1] + 20) {
        const text = pinLabel(record);
        ctx.font = "600 11px system-ui, 'PingFang SC', sans-serif";
        const width = Math.ceil(ctx.measureText(text).width) + 14;
        const box = [x + 11, y - 10, width, 20];
        if (text && !labels.some((other) => box[0] < other[0] + other[2] + 3 && other[0] < box[0] + box[2] + 3 && box[1] < other[1] + other[3] + 2 && other[1] < box[1] + box[3] + 2)) {
          labels.push(box);
          ctx.fillStyle = "rgba(190, 28, 34, .94)";
          roundRect(box[0], box[1], box[2], box[3], 5);
          ctx.fill();
          ctx.fillStyle = "#fff";
          ctx.textAlign = "left";
          ctx.fillText(text, box[0] + 7, y + 0.5);
        }
      }
      ctx.restore();
      state.pins.push({ x: x, y: y, r: 8, record: record, kind: "review" });
    });
  }

  // What a review pin says: the member's mark and the head of the finding.
  function pinLabel(record) {
    const finding = record.review[0];
    const title = String(finding && finding.title || "").replace(/\s+/g, " ").trim();
    const mark = Card.titleOf(record.object);
    const head = title.length > 18 ? title.slice(0, 17) + "…" : title;
    if (!head) return mark;
    return head.indexOf(mark) >= 0 || mark.length > 14 ? head : mark + " · " + head;
  }

  function roundRect(x, y, width, height, radius) {
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(x + width, y, x + width, y + height, radius);
    ctx.arcTo(x + width, y + height, x, y + height, radius);
    ctx.arcTo(x, y + height, x, y, radius);
    ctx.arcTo(x, y, x + width, y, radius);
    ctx.closePath();
  }

  function render2d() {
    const width = dom.canvas.clientWidth || 1;
    const height = dom.canvas.clientHeight || 1;
    ctx.clearRect(0, 0, width, height);
    drawBackground(width, height);
    if (!state.scene) return;
    state.hitRegions = [];
    state.hitFaces = [];
    drawGround(width, height);
    const visible = syncStates();
    const faces = [];
    visible.forEach((record) => {
      record.mesh.faces.forEach((face, faceIndex) => {
        const projected = face.map((point) => project(displayPoint(point, record.object)));
        const depth = projected.reduce((sum, point) => sum + point[2], 0) / projected.length;
        faces.push({ record, faceIndex, projected, depth, rank: record.depthRank == null ? 1 : record.depthRank });
      });
    });
    // Back to front; of faces at one depth the lower rank first, so the higher one shows.
    faces.sort((a, b) => a.depth - b.depth || a.rank - b.rank);
    faces.forEach(drawFace);
    visible.forEach(drawEdges);
    drawPins();
    drawDimensions();
    drawAxes(width, height);
    drawMarquee();
  }

  function isDimmedByFocus(object) {
    return Boolean(state.focusedId) && object.scene_object_id !== state.focusedId;
  }

  function isMultiSelected(object) {
    return Boolean(state.multiIds && state.multiIds.has(object.scene_object_id));
  }

  function drawMarquee() {
    const box = state.marquee;
    if (!box) return;
    const x = Math.min(box.x0, box.x1);
    const y = Math.min(box.y0, box.y1);
    const width = Math.abs(box.x1 - box.x0);
    const height = Math.abs(box.y1 - box.y0);
    ctx.save();
    ctx.fillStyle = "rgba(255, 241, 154, .08)";
    ctx.fillRect(x, y, width, height);
    ctx.strokeStyle = COLORS.selected;
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.2;
    ctx.strokeRect(x, y, width, height);
    ctx.restore();
  }

  function drawBackground(width, height) {
    const gradient = ctx.createLinearGradient(0, 0, 0, height);
    gradient.addColorStop(0, "#101b2a");
    gradient.addColorStop(1, "#080d15");
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, width, height);
  }

  function drawGround(width, height) {
    const spacing = 48;
    ctx.save();
    ctx.strokeStyle = "rgba(117, 145, 178, .07)";
    ctx.lineWidth = 1;
    for (let x = width / 2 % spacing; x < width; x += spacing) {
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke();
    }
    for (let y = height / 2 % spacing; y < height; y += spacing) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke();
    }
    ctx.restore();
  }

  function drawFace(item) {
    const object = item.record.object;
    const style = faceStyle(object, item.record.context, item.faceIndex, item.record.indicative);
    const path = pathFor(item.projected);
    ctx.save();
    ctx.globalAlpha = style.alpha;
    ctx.fillStyle = style.fill;
    ctx.strokeStyle = style.stroke;
    ctx.lineWidth = object.scene_object_id === state.selectedId ? 2 : 0.8;
    if (style.dash.length) ctx.setLineDash(style.dash);
    if (style.fill) ctx.fill(path);
    ctx.stroke(path);
    ctx.restore();
    state.hitRegions.push({ objectId: object.scene_object_id, path, segments: projectedSegments(item.projected) });
    state.hitFaces.push({ objectId: object.scene_object_id, points: item.projected, rank: item.rank });
  }

  function drawEdges(record) {
    const object = record.object;
    const visual = Core.visualState(object, record.context);
    const highlighted = object.scene_object_id === state.selectedId || isMultiSelected(object);
    const color = highlighted ? COLORS.selected : colorFor(object, visual);
    const segments = [];
    ctx.save();
    ctx.strokeStyle = color;
    let edgeAlpha = record.context ? 0.3 : (visual === "omitted" ? 0.65 : 0.88);
    if (isDimmedByFocus(object)) edgeAlpha = 0.1;
    ctx.globalAlpha = edgeAlpha;
    ctx.lineWidth = highlighted ? 2.4 : 1;
    if (["outline", "omitted", "context"].includes(visual)) ctx.setLineDash(visual === "context" ? [3, 6] : [7, 5]);
    if (record.indicative && !highlighted) {
      ctx.strokeStyle = lighten(color, 0.62);
      ctx.setLineDash([6, 4]);
    }
    record.mesh.edges.forEach((edge) => {
      const a = project(displayPoint(edge[0], object));
      const b = project(displayPoint(edge[1], object));
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      segments.push([[a[0], a[1]], [b[0], b[1]]]);
    });
    ctx.restore();
    if (segments.length) state.hitRegions.push({ objectId: object.scene_object_id, path: null, segments });
  }

  function drawDimensions() {
    const showAll = dom.dimensionToggle.checked;
    if (!showAll && !state.selectedId) return;
    state.visible.filter((record) => !record.context).forEach((record) => {
      const selected = record.object.scene_object_id === state.selectedId;
      if (!(showAll || selected)) return;
      if (!(record.object.dimensions || []).length) return;
      Core.dimensionPrimitives(record.object).forEach(drawDimension);
    });
  }

  function drawDimension(dimension) {
    if (dimension.anchors.length === 1) {
      drawElevationMark(dimension);
      return;
    }
    const anchors = dimension.anchors.map(project);
    if (anchors.length < 2) return;
    const color = dimension.status === "unresolved" ? COLORS.dimensionUnresolved : (dimension.status === "derived_from_geometry" ? COLORS.dimensionDerived : COLORS.dimension);
    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.25;
    ctx.setLineDash(dimension.status === "degraded" ? [5, 4] : []);
    ctx.beginPath();
    anchors.forEach((point, index) => index ? ctx.lineTo(point[0], point[1]) : ctx.moveTo(point[0], point[1]));
    ctx.stroke();
    drawArrow(anchors[0], anchors[1], color);
    drawArrow(anchors[anchors.length - 1], anchors[anchors.length - 2], color);
    const middle = anchors[Math.floor((anchors.length - 1) / 2)];
    const next = anchors[Math.ceil((anchors.length - 1) / 2)];
    const x = (middle[0] + next[0]) / 2;
    const y = (middle[1] + next[1]) / 2;
    ctx.font = "600 11px ui-monospace, monospace";
    const width = ctx.measureText(dimension.label).width + 10;
    ctx.fillStyle = "rgba(7, 12, 19, .9)";
    ctx.fillRect(x - width / 2, y - 16, width, 17);
    ctx.fillStyle = color;
    ctx.textAlign = "center";
    ctx.fillText(dimension.label, x, y - 4);
    ctx.restore();
  }

  function drawElevationMark(dimension) {
    const anchor = dimension.anchors[0];
    if (!Array.isArray(anchor) || anchor.length < 3) return;
    const point = project(anchor);
    const color = dimension.status === "unresolved" ? COLORS.dimensionUnresolved : (dimension.status === "derived_from_geometry" ? COLORS.dimensionDerived : COLORS.dimension);
    const tick = 8;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    ctx.moveTo(point[0] - tick, point[1]);
    ctx.lineTo(point[0] + tick, point[1]);
    ctx.moveTo(point[0], point[1] - tick);
    ctx.lineTo(point[0], point[1] + tick);
    ctx.stroke();
    ctx.font = "600 11px ui-monospace, monospace";
    const width = ctx.measureText(dimension.label).width + 10;
    ctx.fillStyle = "rgba(7, 12, 19, .9)";
    ctx.fillRect(point[0] - width / 2, point[1] - 22, width, 17);
    ctx.fillStyle = color;
    ctx.textAlign = "center";
    ctx.fillText(dimension.label, point[0], point[1] - 10);
    ctx.restore();
  }

  function drawArrow(tip, toward, color) {
    const dx = toward[0] - tip[0];
    const dy = toward[1] - tip[1];
    const length = Math.hypot(dx, dy);
    if (length < 1) return;
    const ux = dx / length;
    const uy = dy / length;
    const size = 7;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(tip[0], tip[1]);
    ctx.lineTo(tip[0] + ux * size - uy * size * .45, tip[1] + uy * size + ux * size * .45);
    ctx.lineTo(tip[0] + ux * size + uy * size * .45, tip[1] + uy * size - ux * size * .45);
    ctx.closePath();
    ctx.fill();
  }

  function drawAxes(width, height) {
    const origin = [58, height - 56];
    const axes = [
      { label: "X", vector: projectVector([1, 0, 0]), color: "#ef6e79" },
      { label: "Y", vector: projectVector([0, 1, 0]), color: "#62d99c" },
      { label: "Z", vector: projectVector([0, 0, 1]), color: "#6ea9ef" }
    ];
    ctx.save();
    ctx.font = "600 10px ui-monospace, monospace";
    ctx.lineWidth = 1.5;
    axes.forEach((axis) => {
      const length = Math.hypot(axis.vector[0], axis.vector[1]);
      if (length < 0.05) return;
      const end = [origin[0] + axis.vector[0] * 30, origin[1] + axis.vector[1] * 30];
      ctx.strokeStyle = axis.color; ctx.fillStyle = axis.color;
      ctx.beginPath(); ctx.moveTo(origin[0], origin[1]); ctx.lineTo(end[0], end[1]); ctx.stroke();
      ctx.fillText(axis.label, end[0] + 4, end[1] + 3);
    });
    ctx.restore();
  }

  function lighten(hex, amount) {
    const rgb = Card.hexToRgb(hex).map((value) => Math.round(value + (255 - value) * amount));
    return "rgb(" + rgb.join(",") + ")";
  }

  // Diagonal hatch in the member's colour: the Canvas 2D look of an indicative member.
  const hatchPatterns = new Map();
  function hatchPattern(hex) {
    if (hatchPatterns.has(hex)) return hatchPatterns.get(hex);
    const tile = document.createElement("canvas");
    tile.width = 9;
    tile.height = 9;
    const pen = tile.getContext("2d");
    pen.fillStyle = hex;
    pen.globalAlpha = 0.55;
    pen.fillRect(0, 0, 9, 9);
    pen.globalAlpha = 1;
    pen.strokeStyle = lighten(hex, 0.6);
    pen.lineWidth = 2.4;
    [-9, 0, 9].forEach((shift) => { pen.beginPath(); pen.moveTo(shift - 1, 10); pen.lineTo(shift + 10, -1); pen.stroke(); });
    const pattern = ctx.createPattern(tile, "repeat");
    hatchPatterns.set(hex, pattern);
    return pattern;
  }

  function faceStyle(object, context, faceIndex, indicative) {
    const visual = Core.visualState(object, context);
    const base = colorFor(object, visual);
    const selected = object.scene_object_id === state.selectedId || isMultiSelected(object);
    let alpha = selected
      ? Math.min(1, Core.disciplineFillAlpha(object, visual, context) + 0.08)
      : Math.max(0.04, Core.disciplineFillAlpha(object, visual, context) - (faceIndex % 3) * 0.03);
    // Focus mode: everything except the focused object fades to a ghost so
    // the highlighted target reads instantly.
    if (indicative && visual !== "void") {
      return {
        fill: hatchPattern(base),
        stroke: selected ? COLORS.selected : lighten(base, 0.62),
        alpha: isDimmedByFocus(object) ? 0.06 : (selected ? 0.72 : 0.58),
        dash: [6, 4]
      };
    }
    if (isDimmedByFocus(object)) alpha = Math.min(alpha, 0.06);
    return {
      fill: visual === "void" ? null : base,
      stroke: selected ? COLORS.selected : base,
      alpha: alpha,
      dash: ["outline", "omitted", "context"].includes(visual) ? [6, 4] : []
    };
  }

  function colorFor(object, visual) {
    if (visual === "conflicted") return COLORS.conflicted;
    if (visual === "void") return COLORS.void;
    if (visual === "context") return COLORS.context;
    return familyColor(Card.familyInfo(Card.familyOf(object)));
  }

  // A family's colour in the palette in use: concrete greys with a faint hue (the structural
  // look), or one colour per family. The Canvas 2D painter keeps the family colours.
  function familyColor(family) {
    return state.palette === "structural" && state.mode === "webgl2" && family.concrete ? family.concrete : family.color;
  }

  // ------------------------------------------------------------------ side panels

  function scopeTitle(request) {
    const scope = String(request.scope || "");
    const kind = String(request.scope_kind || "");
    if (kind === "project" || scope === "project" || scope === "global" || scope === "building") return "整栋合模型";
    if (kind === "discipline" || (scope.startsWith("discipline:") && !scope.includes("+"))) return "专业模型";
    if (kind === "storey" || scope.startsWith("storey:")) return "楼层模型";
    if (kind === "discipline_storey" || scope.includes("+storey:")) return "专业×楼层模型";
    if (kind === "object" || isObjectScope(scope)) return "局部构件模型";
    return "场景模型";
  }

  function renderSidebar() {
    const scene = state.scene;
    const request = scene.request;
    const empty = Boolean(scene.empty) || !scene.objects.length;
    dom.title.textContent = empty ? scopeTitle(request) + "（空）" : scopeTitle(request);
    const counts = scene.counts || {};
    const projects = request.project_refs || [];
    const disciplines = request.disciplines || [];
    dom.summary.textContent = `${projects.join(" / ")} · ${disciplines.join(" + ") || "全部专业"}`;
    dom.badges.innerHTML = [
      badge(empty ? "EMPTY" : String(request.scope_kind || request.scope || "scene").toUpperCase(), empty ? "warn" : "good"),
      badge(`${counts.objects || 0} 对象`, ""),
      badge(`${counts.context_objects || 0} 上下文`, ""),
      badge(scene.complete ? "完整" : `${counts.omissions || 0} 未展示`, scene.complete ? "good" : "warn")
    ].join("");
    if (dom.omissionsSection) dom.omissionsSection.classList.toggle("ledger-required", empty);
    if (dom.emptyScene) dom.emptyScene.hidden = !empty;
    renderObjectList();
    renderSelectionCard();
    renderFindingList();
    renderOmissions();
    const shardNote = state.loadedShards.length ? ` · 已载 ${state.loadedShards.length} 片` : "";
    dom.statusLeft.textContent = `${scene.scene_id} · ${String(scene.content_hash || "").slice(0, 12)}${shardNote}`;
    const engine = state.mode === "webgl2" ? "WebGL2 · " + (state.gl.info.renderer || "") : "Canvas 2D 回退";
    dom.statusRight.textContent = `Viewer ${VIEWER_VERSION} · Scene ${scene.schema_version} · ${engine}`;
  }

  function renderObjectList() {
    const rows = listedRecords();
    const query = dom.search ? dom.search.value.trim() : "";
    dom.searchCount.textContent = query ? `匹配 ${rows.length}` : `${rows.length} 个`;
    if (!rows.length) {
      dom.objectList.innerHTML = '<p class="empty">没有匹配的构件。</p>';
      return;
    }
    const shown = rows.slice(0, LIST_LIMIT);
    const chosen = state.byId.get(state.selectedId);
    if (chosen && rows.indexOf(chosen) >= LIST_LIMIT) shown.unshift(chosen);
    dom.objectList.innerHTML = shown.map((record) => {
      const object = record.object;
      const visual = Core.visualState(object, record.context);
      const renderStatus = Core.objectRenderStatus(object);
      return `<button class="object-row" role="option" data-object-id="${attr(object.scene_object_id)}" aria-selected="${object.scene_object_id === state.selectedId}" style="--dot:${colorFor(object, visual)}">
        <i></i><span><strong>${html(Card.titleOf(object))}</strong><small>${html(Card.familyLabel(object))} · ${record.context ? "上下文" : html(object.discipline)}${renderStatus.drawable ? "" : ` · ${html(renderStatus.label)}`}${record.indicative ? ' · <b class="tag-indicative">示意</b>' : ""}</small></span>
      </button>`;
    }).join("") + (rows.length > shown.length ? `<p class="empty">另有 ${rows.length - shown.length} 个，输入编号缩小范围。</p>` : "");
    dom.objectList.querySelectorAll("[data-object-id]").forEach((button) => button.addEventListener("click", () => focusRecord(button.dataset.objectId)));
  }

  function cardContext(record) {
    return {
      findings: record.extraFindings || [],
      labelOf: (id) => {
        const other = state.byId.get(resolveSceneId(id));
        return other ? Card.titleOf(other.object) : "";
      }
    };
  }

  function renderSelectionCard() {
    const record = state.byId.get(state.selectedId);
    if (!record) {
      dom.selectionTitle.textContent = "未选择对象";
      dom.selectionSubtitle.textContent = "单击模型或左侧对象列表查看构件信息。";
      dom.selectionCard.replaceChildren();
      dom.infoCard.hidden = true;
      return;
    }
    const object = record.object;
    const model = Card.cardModel(object, cardContext(record));
    dom.infoCard.hidden = state.infoDismissed;
    dom.selectionTitle.textContent = model.title;
    const multi = state.multiIds && state.multiIds.size > 1 ? ` · 框选 ${state.multiIds.size} 个` : "";
    dom.selectionSubtitle.textContent = `${model.family_label}${model.indicative ? " · " + Card.INDICATIVE_TAG : ""} · ${record.context ? "上下文层" : "选择层"}${multi}`;
    dom.infoCard.classList.toggle("indicative", Boolean(model.indicative));

    const chips = [`<span class="card-chip"><i style="--chip:${model.color}"></i>${html(model.family_label)}</span>`];
    if (model.indicative) chips.unshift(`<span class="card-chip indicative">${html(Card.INDICATIVE_TAG)}</span>`);
    // An indicative member says so before anything else on its card: what it stands for, on
    // what basis it was drawn, and the drawing entities that note rests on.
    let banner = "";
    if (model.indicative) {
      const names = new Map(model.source.drawings.map((item) => [item.drawing_id, item.label]));
      const cited = model.indicative.evidence.map((entry, index) =>
        `<button type="button" class="link-chip" data-open-evidence="${index}" title="在二维图纸中打开这条说明的依据图元">${html(names.get(entry.drawing_id) || entry.drawing_id)}${entry.handles.length ? " · " + entry.handles.length + " 个图元" : ""} ↗</button>`).join("");
      banner = `<div class="indicative-banner" data-field="indicative" data-present="1">
        <strong>示意 · 待确认</strong>
        <p>${html(model.indicative.label || "该构件依据不足，按示意画出，尺寸与位置待确认。")}</p>
        ${model.indicative.value_m != null ? `<small>示意标高：${html(Card.formatElevation(model.indicative.value_m))} m</small>` : ""}
        ${model.indicative.basis ? `<small>依据：${html(INDICATIVE_BASIS[model.indicative.basis] || model.indicative.basis)}</small>` : ""}
        ${cited ? `<div class="indicative-evidence">${cited}</div>` : ""}
      </div>`;
    }
    if (model.verification) chips.push(`<span class="card-chip ${attr(model.verification.tone)}">${html(model.verification.label)}</span>`);
    else chips.push('<span class="card-chip">核对状态未提供</span>');
    if (model.review_findings.length) chips.push(`<span class="card-chip danger">审查问题 ${model.review_findings.length}</span>`);
    if (model.assembly_issues.length) chips.push(`<span class="card-chip warn">组装问题 ${model.assembly_issues.length}</span>`);
    if (record.assumed) chips.push('<span class="card-chip warn">缺标高·按假定层高画</span>');

    const fieldRows = model.fields.filter((field) => !(field.optional && !field.present) && !["relations", "source_drawings", "handles", "review_findings", "indicative"].includes(field.key)).map((field) => {
      const classes = [field.present ? "" : "missing", field.warn ? "warn" : ""].filter(Boolean).join(" ");
      const note = field.note ? `<small>${html(field.note)}</small>` : "";
      return `<dt>${html(field.label)}</dt><dd class="${classes}" data-field="${attr(field.key)}" data-present="${field.present ? 1 : 0}">${field.present ? html(field.value) : "—"}${note}</dd>`;
    }).join("");

    const relations = model.relations.length
      ? model.relations.map((relation) => `<dt>${html(relation.label)}</dt><dd>${relation.targets.map((target) => {
        const sceneId = resolveSceneId(target);
        const other = sceneId ? state.byId.get(sceneId) : null;
        return other
          ? `<button type="button" class="link-chip" data-goto="${attr(sceneId)}">${html(Card.titleOf(other.object))}</button>`
          : `<span class="link-chip unknown" title="${attr(target)}">不在本场景</span>`;
      }).join("")}</dd>`).join("")
      : "";

    const source = model.source;
    const drawings = source.drawings.length
      ? source.drawings.map((item) => `<button type="button" class="link-chip" data-open-drawing="${attr(item.drawing_id)}" title="在二维图纸中打开并高亮">${html(item.label)} ↗</button>`).join("")
      : '<span class="missing">—</span>';
    const handles = source.handles.length
      ? `<span class="handle-list">${source.handles.map((handle) => `<code>${html(handle)}</code>`).join("")}</span>${source.handles_total > source.handles.length ? `<small>共 ${source.handles_total} 个句柄</small>` : ""}`
      : "—";

    const findings = model.review_findings.concat(model.assembly_issues).map((finding) =>
      `<div class="finding-item ${finding.kind === "assembly" ? "assembly" : ""}">${html(finding.title)}<small>${finding.kind === "assembly" ? "组装问题" : "审查问题"}${finding.code ? " · " + html(finding.code) : ""}${finding.severity ? " · " + html(finding.severity) : ""}${finding.status ? " · " + html(finding.status) : ""}</small>${
        finding.kind === "review" && finding.drawing_id
          ? `<button type="button" class="link-chip" data-open-finding="${attr(finding.id)}" data-finding-drawing="${attr(finding.drawing_id)}" title="在二维图纸中打开这条审查问题">在图纸中查看 ↗</button>`
          : ""}</div>`
    ).join("") || '<p class="empty">没有关联的审查问题。</p>';

    const status = model.status;
    const statusRows = [
      ["总状态", status.status], ["几何", status.geometry], ["竖向", status.vertical], ["身份", status.identity],
      ["3D 绘制", Core.objectRenderStatus(object).label],
      ["缺失字段", status.missing_fields.join("、")]
    ].filter((row) => row[1]).map((row) => `<dt>${html(row[0])}</dt><dd>${html(row[1])}</dd>`).join("");

    const dimensions = (object.dimensions || []).map((dimension) => {
      const drawStatus = Core.dimensionRenderStatus(object, dimension);
      return `<div class="dimension-row ${dimension.status === "unresolved" || !drawStatus.drawable ? "unresolved" : ""}">
        <strong>${html(Core.formatDimension(dimension))}</strong>
        <small>${html(dimension.kind)} · ${html(dimension.status)} · 锚点 ${(dimension.anchors || []).length}</small>
        <small>${html(drawStatus.label)}</small>
      </div>`;
    }).join("");

    const ids = [
      ["构件 ID", model.component_id], ["Scene Object", object.scene_object_id],
      ["Solid", object.solid_id], ["来源事实", source.facts.join("、")], ["读取工具", source.tool]
    ].filter((row) => row[1]).map((row) => `<dt>${html(row[0])}</dt><dd>${html(row[1])}</dd>`).join("");

    dom.selectionCard.innerHTML = `
      <div class="card-chips">${chips.join("")}</div>
      ${banner}
      <div class="card-actions">
        <button type="button" class="primary" data-action="open-source"${source.drawings.length ? "" : " disabled"} title="在二维图纸中打开来源图并高亮句柄">在图纸中查看</button>
        <button type="button" data-action="focus">聚焦</button>
        <button type="button" data-action="isolate">${state.isolateIds ? "取消隔离" : "隔离"}</button>
      </div>
      <section class="card-group" data-group="params"><h3>构件参数</h3><dl class="card-fields">${fieldRows}</dl></section>
      <section class="card-group" data-group="relations"><h3>关系</h3>${relations ? `<dl class="card-fields" data-field="relations" data-present="1">${relations}</dl>` : '<p class="empty" data-field="relations" data-present="0">场景包未给出与其它构件的关系。</p>'}</section>
      <section class="card-group" data-group="source"><h3>来源图与句柄</h3><dl class="card-fields">
        <dt>来源图</dt><dd data-field="source_drawings" data-present="${source.drawings.length ? 1 : 0}">${drawings}</dd>
        <dt>句柄</dt><dd class="${source.handles.length ? "" : "missing"}" data-field="handles" data-present="${source.handles.length ? 1 : 0}">${handles}</dd>
      </dl></section>
      <section class="card-group" data-group="findings" data-field="review_findings" data-present="${model.review_findings.length ? 1 : 0}"><h3>相关审查问题</h3>${findings}</section>
      <section class="card-group" data-group="status"><h3>核对状态</h3><dl class="card-fields">${statusRows}</dl></section>
      ${dimensions ? `<section class="card-group"><h3>尺寸</h3>${dimensions}</section>` : ""}
      <section class="card-group"><h3>标识</h3><dl class="card-fields">${ids}</dl>
        <details><summary>原始展示属性</summary><pre class="muted">${html(JSON.stringify(object.display || {}, null, 2))}</pre></details></section>`;
  }

  function onCardClick(event) {
    const record = state.byId.get(state.selectedId);
    if (!record) return;
    const goto = event.target.closest("[data-goto]");
    if (goto) {
      focusRecord(goto.dataset.goto);
      return;
    }
    const evidence = event.target.closest("[data-open-evidence]");
    if (evidence) {
      openEvidence(record, Number(evidence.dataset.openEvidence));
      return;
    }
    const drawing = event.target.closest("[data-open-drawing]");
    if (drawing) {
      openSource(record, drawing.dataset.openDrawing);
      return;
    }
    const finding = event.target.closest("[data-open-finding]");
    if (finding) {
      openFinding(record, finding.dataset.openFinding, finding.dataset.findingDrawing);
      return;
    }
    const action = event.target.closest("[data-action]");
    if (!action) return;
    if (action.dataset.action === "open-source") openSource(record, "");
    else if (action.dataset.action === "focus") {
      if (record.bounds) applyFitBounds(displayBounds(record), 0.4, true);
    } else if (action.dataset.action === "isolate") {
      if (state.isolateIds) clearIsolation();
      else {
        state.isolateIds = new Set(state.multiIds && state.multiIds.size ? [...state.multiIds] : [record.object.scene_object_id]);
        fitVisible();
        updateRuntime();
      }
      renderSelectionCard();
    }
  }

  // Hand the source drawing and its CAD handles to the host, which opens the sheet and highlights.
  function openSource(record, drawingId) {
    const payload = Card.sourceJump(record.object, drawingId);
    if (!payload) {
      showToast("场景包没有给出该构件的来源图");
      return null;
    }
    state.lastSourceJump = payload;
    if (!postToParent(payload)) showToast("独立打开的查看器无法跳转图纸：" + payload.drawing_id);
    return payload;
  }

  // Hand the drawing entities behind an indicative member's note to the host.
  function openEvidence(record, index) {
    const indicative = record.indicative;
    const payload = indicative ? Card.evidenceJump(record.object, indicative.evidence[index]) : null;
    if (!payload) return null;
    state.lastSourceJump = payload;
    if (!postToParent(payload)) showToast("独立打开的查看器无法跳转图纸：" + payload.drawing_id);
    return payload;
  }

  // Hand a review finding to the host, which opens its sheet with the finding's marks.
  function openFinding(record, findingId, drawingId) {
    const payload = {
      type: "cdm-shower3d-open-finding",
      finding_id: String(findingId || ""),
      drawing_id: String(drawingId || ""),
      scene_object_id: record.object.scene_object_id
    };
    if (!postToParent(payload)) showToast("独立打开的查看器无法跳转图纸：" + payload.drawing_id);
    return payload;
  }

  function showToast(message) {
    dom.toast.textContent = message;
    dom.toast.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { dom.toast.hidden = true; }, 2600);
  }

  function renderOmissions() {
    const omissions = state.scene.omissions || [];
    dom.omissionList.innerHTML = omissions.length ? omissions.slice(0, LIST_LIMIT).map((item) => `<div class="omission">
      <strong>${html(item.reason)}</strong>
      <span>${html(item.object_ref || item.scene_object_id || item.project_ref || "未指定对象")}</span>
      ${item.detail ? `<span>${html(item.detail)}</span>` : ""}
    </div>`).join("") : '<p class="empty">无省略记录</p>';
  }

  function showEmptyViewer() {
    dom.loading.hidden = true;
    if (dom.emptyScene) dom.emptyScene.hidden = true;
    hideShardBanner();
    dom.app.setAttribute("aria-busy", "false");
    dom.title.textContent = "等待 SceneBundle";
    dom.summary.textContent = "查看器已从空目录成功生成。写入场景包后重新构建索引即可。";
    dom.badges.innerHTML = badge("0 SCENES", "warn");
    dom.objectList.innerHTML = '<p class="empty">尚无场景对象。</p>';
    dom.omissionList.innerHTML = '<p class="empty">尚无省略记录。</p>';
    dom.statusLeft.textContent = "viewer ready · no scene package";
    resizeCanvas();
  }

  function showError(error) {
    dom.loading.hidden = true;
    dom.error.hidden = false;
    if (dom.emptyScene) dom.emptyScene.hidden = true;
    dom.error.textContent = `3D_Shower 无法载入：${error && error.message ? error.message : error}`;
    dom.app.setAttribute("aria-busy", "false");
    window.CDM_IR_3D_ERROR = String(error && error.stack || error);
  }

  // ------------------------------------------------------------------ projection helpers

  function basis() {
    return Engine.cameraBasis(state.camera);
  }

  function displayPoint(point, object) {
    const gap = explodeGap();
    if (!gap) return point;
    const record = state.byId.get(object && object.scene_object_id);
    const dz = record ? record.storeyIndex * gap : Core.explodeOffsetZ(object, facets().storeys || [], gap);
    return [point[0], point[1], point[2] + dz];
  }

  function project(point) {
    const unit = projectUnit(point);
    return [
      dom.canvas.clientWidth / 2 + state.camera.pan[0] + unit[0] * state.camera.zoom,
      dom.canvas.clientHeight / 2 + state.camera.pan[1] - unit[1] * state.camera.zoom,
      unit[2]
    ];
  }

  function projectUnit(point) {
    const axes = basis();
    const delta = [0, 1, 2].map((axis) => point[axis] - state.camera.target[axis]);
    return [dot(delta, axes.right), dot(delta, axes.up), dot(delta, axes.depth)];
  }

  function projectVector(vector) {
    const axes = basis();
    return [dot(vector, axes.right), -dot(vector, axes.up)];
  }

  function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
  function clamp(value, low, high) { return Math.max(low, Math.min(high, value)); }

  function pathFor(projected) {
    const path = new Path2D();
    projected.forEach((point, index) => index ? path.lineTo(point[0], point[1]) : path.moveTo(point[0], point[1]));
    path.closePath();
    return path;
  }

  function projectedSegments(projected) {
    return projected.map((point, index) => [[point[0], point[1]], [projected[(index + 1) % projected.length][0], projected[(index + 1) % projected.length][1]]]);
  }

  function distanceToSegment(point, start, end) {
    const dx = end[0] - start[0];
    const dy = end[1] - start[1];
    const length2 = dx * dx + dy * dy;
    if (!length2) return Math.hypot(point[0] - start[0], point[1] - start[1]);
    const t = clamp(((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length2, 0, 1);
    return Math.hypot(point[0] - (start[0] + t * dx), point[1] - (start[1] + t * dy));
  }

  function badge(label, tone) { return `<span class="badge ${tone}">${html(label)}</span>`; }
  function html(value) { return String(value == null ? "" : value).replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]); }
  function attr(value) { return html(value); }

  async function fetchJson(path) {
    if (location.protocol === "file:") throw new Error(`${path} 缺失；file:// 模式必须保留生成的 data.js`);
    const response = await fetch(path, { cache: "no-store" });
    if (!response.ok) throw new Error(`${path} HTTP ${response.status}`);
    return response.json();
  }

  function enabledLayers() {
    const all = new Set();
    const on = new Set();
    dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => {
      all.add(box.dataset.layer);
      if (box.checked) on.add(box.dataset.layer);
    });
    return { all: [...all], on: [...on] };
  }

  function updateQuery(sceneId) {
    try {
      const url = new URL(location.href);
      if (sceneId) url.searchParams.set("scene", sceneId);
      const storey = dom.storeySelect.value;
      if (storey) url.searchParams.set("storey", storey);
      else url.searchParams.delete("storey");
      if (state.wideScope && state.parentScope) url.searchParams.set("scope", state.parentScope);
      else url.searchParams.delete("scope");
      const active = selectedDisciplines();
      if (active.length === 1) url.searchParams.set("discipline", active[0]);
      else url.searchParams.delete("discipline");
      const layers = enabledLayers();
      if (layers.on.length && layers.on.length < layers.all.length) url.searchParams.set("layers", layers.on.join(","));
      else url.searchParams.delete("layers");
      if (indicativeShown()) url.searchParams.delete("indicative");
      else url.searchParams.set("indicative", "0");
      const level = levelOf(currentStorey());
      if (level) url.searchParams.set("level", level.short);
      else url.searchParams.delete("level");
      history.replaceState(null, "", url);
    } catch (_) {
      /* file:// implementations may disallow history mutation; scene still loads. */
    }
  }

  // ------------------------------------------------------------------ look: palette, light, effects

  // The bright sky and the structural light: WebGL with the effects switch on. On a GPU the
  // renderer adds shadows, the ground plate and ambient occlusion; a software GL gets the sky
  // and the palette only, at the cost it always had.
  function skyLook() {
    return state.mode === "webgl2" && Boolean(dom.fxToggle && dom.fxToggle.checked);
  }

  function effectsOn() {
    return skyLook() && Boolean(state.gl && state.gl.info.effects);
  }

  function qaMode() {
    return Boolean(dom.qaToggle && dom.qaToggle.checked);
  }

  function applyLook() {
    const sky = skyLook();
    dom.app.dataset.look = sky ? "sky" : "dark";
    dom.app.dataset.palette = state.palette;
    // Without a GPU the page itself is composited in software, where every blurred shadow under
    // a panel costs about as much as the first picture of the model: the panels go flat.
    dom.app.classList.toggle("plain", !(state.gl && state.gl.info.effects));
    if (state.gl) state.gl.background = sky ? SKY : DARK;
    if (dom.lookSwitch) dom.lookSwitch.querySelectorAll("button[data-look]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.look === state.palette)));
    if (dom.fxToggle && state.mode === "webgl2" && state.gl && !state.gl.info.effects) {
      dom.fxToggle.parentElement.title = "没有显卡：阴影、环境遮蔽与地面已自动关闭，只保留天空与配色";
    }
    if (!state.scene) return;
    syncColors();
    renderLegend();
    renderObjectList();
    invalidate();
  }

  function setPalette(name) {
    if (name !== "structural" && name !== "category") return state.palette;
    state.palette = name;
    applyLook();
    return state.palette;
  }

  // Bounds of everything drawn (the members that show and the ghost storeys), exploded.
  function shownBounds() {
    const bounds = Engine.mergeBounds(state.visible.concat(state.ghosts).map(displayBounds));
    return bounds;
  }

  // The axis grid of the scene (shower3d-stage.js works it out from the columns' grid anchors),
  // with the span its lines are drawn over. null when the members name no axes.
  function sceneGrid() {
    if (state.grid !== undefined) return state.grid;
    state.grid = null;
    if (!state.scene) return null;
    const axes = Stage.gridAxes(state.scene.objects);
    if (axes.x.length < 2 || axes.y.length < 2) return null;
    const xs = axes.x.map((axis) => axis.at_m);
    const ys = axes.y.map((axis) => axis.at_m);
    const reach = 4;
    state.grid = { x: axes.x, y: axes.y, xs: xs, ys: ys, span: [xs[0] - reach, xs[xs.length - 1] + reach, ys[0] - reach, ys[ys.length - 1] + reach], basis: axes.basis };
    return state.grid;
  }

  function gridShown() {
    return Boolean(dom.gridToggle && dom.gridToggle.checked) && Boolean(sceneGrid());
  }

  // What the renderer needs for the structural look; null where it does not draw it.
  function effectsFrame() {
    if (!effectsOn() || !state.fxArmed) return null;
    const bounds = shownBounds();
    if (!bounds) return null;
    const grid = gridShown() ? sceneGrid() : null;
    let x0 = bounds.min[0]; let x1 = bounds.max[0]; let y0 = bounds.min[1]; let y1 = bounds.max[1];
    if (grid) {
      x0 = Math.min(x0, grid.span[0]); x1 = Math.max(x1, grid.span[1]);
      y0 = Math.min(y0, grid.span[2]); y1 = Math.max(y1, grid.span[3]);
    }
    const half = [(x1 - x0) / 2 + GROUND.margin, (y1 - y0) / 2 + GROUND.margin];
    const z = bounds.min[2] - 0.03;
    state.groundZ = z;
    const growing = state.grow.active && state.grow.t < 1;
    return {
      shadows: true,
      ao: true,
      grain: true,
      bounds: { min: [x0 - 2, y0 - 2, z - 0.5], max: [x1 + 2, y1 + 2, bounds.max[2] + (growing ? GROW.drop : 0)] },
      ground: { z: z, rect: [(x0 + x1) / 2, (y0 + y1) / 2, half[0], half[1]], round: 10, fade: Math.max(14, Math.max(half[0], half[1]) * 0.45), color: GROUND.color, line: GROUND.line },
      grid: grid ? { x: grid.xs, y: grid.ys, span: grid.span } : null,
      growDrop: growing ? GROW.drop : 0,
      aoRadius: 0.9,
      aoStrength: 0.9
    };
  }

  // Axis bubbles at the near ends of the grid lines and the storey elevations beside the model.
  function drawGridAndLevels() {
    if (!(dom.gridToggle && dom.gridToggle.checked) || !state.visible.length) return;
    const bounds = shownBounds();
    if (!bounds) return;
    const sky = skyLook();
    const grid = sceneGrid();
    const size = viewSize();
    const z = effectsOn() && state.groundZ != null ? state.groundZ : bounds.min[2];
    ctx.save();
    if (grid && state.camera.elevation > 0.03) {
      const reach = 11 / Math.max(state.camera.zoom, 1e-6) + 0.6;
      const midX = (grid.span[0] + grid.span[1]) / 2;
      const midY = (grid.span[2] + grid.span[3]) / 2;
      const southNear = project([midX, grid.span[2], z])[2] >= project([midX, grid.span[3], z])[2];
      const westNear = project([grid.span[0], midY, z])[2] >= project([grid.span[1], midY, z])[2];
      const drawn = [];
      const bubble = (world, label, stub) => {
        const at = project(world);
        if (at[0] < -12 || at[1] < -12 || at[0] > size[0] + 12 || at[1] > size[1] + 12) return;
        if (drawn.some((other) => Math.hypot(other[0] - at[0], other[1] - at[1]) < 21)) return;
        drawn.push(at);
        if (!effectsOn()) {
          // without the ground plate there are no lines on it: a short stub shows the direction
          const end = project(stub);
          ctx.strokeStyle = sky ? "rgba(50, 70, 100, .55)" : "rgba(160, 185, 215, .5)";
          ctx.lineWidth = 1;
          ctx.beginPath(); ctx.moveTo(at[0], at[1]); ctx.lineTo(end[0], end[1]); ctx.stroke();
        }
        ctx.fillStyle = sky ? "rgba(255, 255, 255, .95)" : "rgba(16, 24, 38, .92)";
        ctx.strokeStyle = sky ? "#40536f" : "#9fb4d0";
        ctx.lineWidth = 1.3;
        ctx.beginPath(); ctx.arc(at[0], at[1], 10, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.fillStyle = sky ? "#1d2a3e" : "#e3ecf8";
        ctx.font = (String(label).length > 2 ? "600 8px" : "700 11px") + " ui-sans-serif, system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, at[0], at[1] + 0.5);
      };
      const yEnd = southNear ? grid.span[2] : grid.span[3];
      const xEnd = westNear ? grid.span[0] : grid.span[1];
      grid.x.forEach((axis) => bubble([axis.at_m, yEnd + (southNear ? -reach : reach), z], axis.label, [axis.at_m, yEnd + (southNear ? 3 : -3), z]));
      grid.y.forEach((axis) => bubble([xEnd + (westNear ? -reach : reach), axis.at_m, z], axis.label, [xEnd + (westNear ? 3 : -3), axis.at_m, z]));
    }
    drawLevelMarks(bounds, sky, size);
    ctx.restore();
  }

  // Storey elevations on the vertical edge of the model's box that is leftmost on screen.
  function drawLevelMarks(bounds, sky, size) {
    const levels = state.levels.filter((level) => level.low_m != null);
    if (!levels.length || Math.abs(state.camera.elevation) > 1.2) return;
    const single = currentStorey();
    const gap = explodeGap();
    const shown = new Set();
    state.visible.forEach((record) => record.storeys.forEach((id) => shown.add(id)));
    const midZ = (bounds.min[2] + bounds.max[2]) / 2;
    let corner = null;
    [[bounds.min[0], bounds.min[1]], [bounds.max[0], bounds.min[1]], [bounds.min[0], bounds.max[1]], [bounds.max[0], bounds.max[1]]].forEach((xy) => {
      const at = project([xy[0], xy[1], midZ]);
      if (!corner || at[0] < corner.x) corner = { x: at[0], xy: xy };
    });
    const marks = [];
    levels.forEach((level) => {
      if (single ? level.id !== single : !shown.has(level.id)) return;
      marks.push({ z: level.low_m + level.index * gap, text: level.short, strong: Boolean(single) });
      if (single && level.high_m != null) marks.push({ z: level.high_m + level.index * gap, text: Stage.formatLevel(level.high_m), strong: false });
    });
    ctx.font = "600 11px ui-monospace, 'SF Mono', Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    let lastY = Infinity;
    marks.sort((a, b) => a.z - b.z).forEach((mark) => {
      const at = project([corner.xy[0], corner.xy[1], mark.z]);
      if (at[1] < 8 || at[1] > size[1] - 8 || at[0] < 70 || lastY - at[1] < 13) return;
      lastY = at[1];
      const x = at[0] - 10;
      ctx.strokeStyle = sky ? "rgba(40, 58, 86, .7)" : "rgba(170, 192, 220, .7)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(at[0] - 2, at[1]); ctx.lineTo(x - 22, at[1]);
      // the elevation mark of a drawing: a small triangle standing on the level line
      ctx.moveTo(x - 6, at[1]); ctx.lineTo(x - 11, at[1] - 6); ctx.lineTo(x - 16, at[1]); 
      ctx.stroke();
      const label = mark.text;
      if (sky) {
        ctx.lineWidth = 3;
        ctx.strokeStyle = "rgba(255, 255, 255, .85)";
        ctx.strokeText(label, x - 26, at[1]);
      }
      ctx.fillStyle = sky ? (mark.strong ? "#0c1a30" : "#2a3b55") : (mark.strong ? "#fff" : "#c3d2e6");
      ctx.fillText(label, x - 26, at[1]);
    });
  }

  // ------------------------------------------------------------------ storeys: the whole building or one storey

  function storeyBoxes() {
    return [...dom.storeyToggles.querySelectorAll("input.storey-box")];
  }

  // The storey shown alone, or null when the whole building (or a hand-picked set) shows.
  function currentStorey() {
    const boxes = storeyBoxes();
    if (boxes.length < 2) return null;
    const on = boxes.filter((box) => box.checked);
    return on.length === 1 && on[0].dataset.storey !== NO_STOREY ? on[0].dataset.storey : null;
  }

  function storeyMode() {
    const boxes = storeyBoxes();
    const on = boxes.filter((box) => box.checked).length;
    if (!boxes.length || on === boxes.length) return "all";
    return currentStorey() ? "single" : "custom";
  }

  // Storeys of the switcher: the levels that hold members, lowest first.
  function railLevels() {
    const present = new Set(storeyBoxes().map((box) => box.dataset.storey));
    return state.levels.filter((level) => present.has(level.id));
  }

  function levelOf(id) {
    return state.levels.find((level) => level.id === id) || null;
  }

  // Members of the storeys next to the one shown alone, drawn grey for reference when asked.
  function ghostRecords(filters, visible) {
    if (!state.ghost || !filters.storeys || state.mode !== "webgl2") return [];
    const single = currentStorey();
    if (!single) return [];
    const levels = railLevels();
    const at = levels.findIndex((level) => level.id === single);
    const near = new Set([levels[at - 1], levels[at + 1]].filter(Boolean).map((level) => level.id));
    if (!near.size) return [];
    const shown = new Set(visible);
    const loose = Object.assign({}, filters, { storeys: null });
    return state.records.filter((record) => record.drawable && !shown.has(record) && record.storeys.some((id) => near.has(id)) && recordShown(record, loose));
  }

  // The switcher on the canvas: the whole building on top, then the storeys from the roof down.
  function renderRail() {
    if (!dom.storeyRail) return;
    const levels = railLevels();
    if (levels.length < 2) {
      dom.storeyRail.hidden = true;
      dom.storeyRail.innerHTML = "";
      syncStage();
      return;
    }
    const rows = levels.slice().reverse().map((level) =>
      `<button type="button" data-storey="${attr(level.id)}" aria-pressed="false" title="只看 ${attr(level.name)}${level.foundation ? "（含基础）" : ""}">${level.foundation ? '<span class="tag">基础</span>' : ""}${html(level.name)}</button>`);
    dom.storeyRail.innerHTML = `
      <div class="rail-list" role="group" aria-label="楼层">
        <button type="button" class="rail-all" data-storey="" aria-pressed="true" title="整栋楼（Home）">全景</button>
        ${rows.join("")}
      </div>
      <div class="rail-steps"><button type="button" data-step="1" title="上一层（PageUp 或 ]）">▲ 上层</button><button type="button" data-step="-1" title="下一层（PageDown 或 [）">▼ 下层</button></div>
      <div class="rail-tools">
        <button type="button" data-rail="top" title="从正上方看本层（T）">俯视本层</button>
        <label title="把上下相邻两层画成半透明灰色作参照"><input type="checkbox" id="storey-ghost"${state.ghost ? " checked" : ""}> 邻层参考</label>
      </div>`;
    dom.storeyRail.hidden = false;
    if (dom.storeyPicker) dom.storeyPicker.hidden = !state.wideScope;
    syncStage();
  }

  // The switcher's pressed button and the banner: storey name, elevations, members by family.
  function syncStage() {
    if (!dom.storeyRail || !dom.stageBanner) return;
    const mode = storeyMode();
    const single = currentStorey();
    dom.storeyRail.querySelectorAll("button[data-storey]").forEach((button) => {
      button.setAttribute("aria-pressed", String(mode === "single" ? button.dataset.storey === single : mode === "all" && button.dataset.storey === ""));
    });
    const top = dom.storeyRail.querySelector('[data-rail="top"]');
    if (top) top.textContent = single ? "俯视本层" : "俯视";
    const ghost = dom.storeyRail.querySelector("#storey-ghost");
    if (ghost) {
      ghost.disabled = !single || state.mode !== "webgl2";
      ghost.parentElement.classList.toggle("off", ghost.disabled);
    }
    if (!state.scene || !state.levels.length) { dom.stageBanner.hidden = true; return; }
    const counts = new Map();
    let total = 0;
    state.visible.forEach((record) => {
      if (record.context) return;
      total += 1;
      counts.set(record.family, (counts.get(record.family) || 0) + 1);
    });
    const parts = Card.FAMILIES.filter((family) => counts.has(family.id)).map((family) => `${html(family.label)}<b>${counts.get(family.id)}</b>`);
    const levels = railLevels();
    let head;
    if (single) {
      const level = levelOf(single);
      const height = level && level.low_m != null && level.high_m != null ? ` · 层高 ${(level.high_m - level.low_m).toFixed(3)} m` : "";
      const order = levels.findIndex((item) => item.id === single) + 1;
      head = `<span class="kind">${level && level.foundation ? "基础层" : "单层"} ${order}/${levels.length}</span><strong>${html(level ? level.name : single)}</strong><span>结构标高 (m)${height}</span>`;
    } else if (mode === "custom") {
      head = `<span class="kind">自选楼层</span><strong>${storeyBoxes().filter((box) => box.checked).length}/${storeyBoxes().length} 层</strong>`;
    } else {
      const known = levels.filter((level) => level.low_m != null);
      const range = known.length ? `${known[0].short}～${Stage.formatLevel(Math.max(...known.map((level) => level.top_m != null ? level.top_m : level.low_m)))}` : "";
      head = `<span class="kind">全景</span><strong>${levels.length} 层</strong><span>${html(range)} m</span>`;
    }
    dom.stageBanner.innerHTML = `${head}<span class="counts">${total} 个构件 · ${parts.join(" · ")}</span>`;
    dom.stageBanner.hidden = false;
    dom.stageBanner.dataset.storey = single || "";
    dom.stageBanner.dataset.mode = mode;
  }

  // Show one storey alone (its id), or the whole building (""). The camera flies to what shows;
  // `top` looks straight down on it.
  function goStorey(id, options) {
    const settings = options || {};
    const boxes = storeyBoxes();
    const wanted = id ? String(id) : "";
    if (wanted && !boxes.some((box) => box.dataset.storey === wanted)) return false;
    boxes.forEach((box) => { box.checked = wanted ? box.dataset.storey === wanted : true; });
    state.focusedId = null;
    syncGroupHeads();
    renderObjectList();
    syncStates();
    syncStage();
    if (settings.top) setView("top", { animate: settings.animate !== false });
    else if (settings.fit !== false) applyFitBounds(visibleBounds(), wanted ? 0.72 : null, settings.animate !== false, 560);
    else invalidate();
    updateRuntime();
    updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
    return true;
  }

  // One storey up (+1) or down (-1); past the roof or below the foundation comes the whole building.
  function stepStorey(delta) {
    const levels = railLevels();
    if (levels.length < 2) return false;
    const single = currentStorey();
    const at = single ? levels.findIndex((level) => level.id === single) : -1;
    let next;
    if (at < 0) next = delta > 0 ? 0 : levels.length - 1;
    else next = at + delta;
    return goStorey(next < 0 || next >= levels.length ? "" : levels[next].id, { animate: true });
  }

  // A storey named by the host: an id, an elevation ("4.150", 4.15) or a range name.
  function resolveStorey(token) {
    const text = String(token == null ? "" : token).trim();
    const levels = railLevels();
    const exact = levels.find((level) => level.id === text || level.name === text || level.short === text);
    if (exact) return exact.id;
    const value = Number(text);
    if (text && Number.isFinite(value)) {
      const hit = levels.find((level) => level.low_m != null && Math.abs(level.low_m - value) < 0.0015);
      if (hit) return hit.id;
    }
    return null;
  }

  // The storey a drawing shows, from the members the scene read from it.
  function storeyForDrawing(drawingId) {
    if (!state.drawingMembers) {
      state.drawingMembers = state.allRecords.filter((record) => !record.context && record.storeys.length).map((record) => ({
        storeys: record.storeys,
        drawings: Card.sourceOf(record.object).drawings.map((drawing) => drawing.drawing_id)
      })).filter((member) => member.drawings.length);
    }
    const hit = Stage.storeyOfDrawing(state.drawingMembers, drawingId, railLevels().map((level) => level.id));
    // a sheet whose members are spread over the building (a schedule, a section) shows no one storey
    return hit && hit.share >= 0.5 ? hit : null;
  }

  // {type: "cdm-shower3d-camera", action: "storey", storey | drawing_id, top, animate}: the host
  // sends the viewer to a storey, named outright or by the floor plan it has open. The answer
  // ("cdm-shower3d-storey") says where the viewer went.
  function hostStorey(data) {
    let id = "";
    let basis = "all";
    const named = data.storey != null && data.storey !== "" && data.storey !== "all";
    if (named) {
      id = resolveStorey(data.storey);
      basis = "storey";
    } else if (data.drawing_id) {
      const hit = storeyForDrawing(String(data.drawing_id));
      id = hit ? hit.storey : null;
      basis = "drawing";
    }
    if (id === null) {
      postToParent({ type: "cdm-shower3d-storey", matched: false, storey: currentStorey() || "", basis: basis, drawing_id: data.drawing_id || "" });
      return false;
    }
    stopShow();
    goStorey(id, { animate: data.animate !== false, top: Boolean(data.top) });
    const level = levelOf(id);
    postToParent({ type: "cdm-shower3d-storey", matched: true, storey: id, name: level ? level.name : "", basis: basis, drawing_id: data.drawing_id || "" });
    return true;
  }

  // ?level=<storey id or elevation>, ?drawing=<drawing id>, ?demo=1, ?grow=1, ?present=1
  function applyUrlStage(params) {
    if (!state.scene) return;
    const level = params.get("level");
    const drawing = params.get("drawing");
    if (level) {
      const id = resolveStorey(level);
      if (id) goStorey(id, { animate: false });
    } else if (drawing) {
      const hit = storeyForDrawing(drawing);
      if (hit) goStorey(hit.storey, { animate: false });
    }
    if (params.get("present") === "1") setPresent(true);
    if (params.get("demo") === "1") startTour();
    else if (params.get("grow") === "1") startGrowth();
  }

  function bindStageEvents() {
    if (dom.storeyRail) {
      dom.storeyRail.addEventListener("click", (event) => {
        const storey = event.target.closest("button[data-storey]");
        if (storey) { goStorey(storey.dataset.storey, { animate: true }); return; }
        const step = event.target.closest("button[data-step]");
        if (step) { stepStorey(Number(step.dataset.step)); return; }
        if (event.target.closest('[data-rail="top"]')) setView("top", { animate: true });
      });
      dom.storeyRail.addEventListener("change", (event) => {
        if (event.target.id !== "storey-ghost") return;
        state.ghost = event.target.checked;
        invalidate();
      });
    }
    if (dom.lookSwitch) dom.lookSwitch.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-look]");
      if (button) setPalette(button.dataset.look);
    });
    if (dom.fxToggle) dom.fxToggle.addEventListener("change", applyLook);
    if (dom.explodeRange) dom.explodeRange.addEventListener("input", onExplodeRange);
    if (dom.growButton) dom.growButton.addEventListener("click", () => { if (state.grow.active && !state.tour) stopGrowth(); else startGrowth(); });
    if (dom.tourButton) dom.tourButton.addEventListener("click", () => { if (state.tour) stopShow(); else startTour(); });
    if (dom.shotButton) dom.shotButton.addEventListener("click", () => exportScreenshot(0));
    if (dom.growPlay) dom.growPlay.addEventListener("click", () => { if (state.tour) { if (state.tour.playing) pauseTour(); else playTour(); } else toggleGrowth(); });
    if (dom.growRange) dom.growRange.addEventListener("input", () => {
      const k = Number(dom.growRange.value) / 1000;
      if (state.tour) { pauseTour(); seekTour(k * state.tour.plan.duration); }
      else { state.grow.playing = false; seekGrowth(k); }
    });
    if (dom.growSpeed) dom.growSpeed.addEventListener("change", () => { state.grow.speed = Number(dom.growSpeed.value) || 1; });
    if (dom.growClose) dom.growClose.addEventListener("click", () => { if (state.tour) stopShow(); else stopGrowth(); });
  }

  // ------------------------------------------------------------------ growth: the building in construction order

  // When each member appears (0..1) and the stages on the way: the foundation, then storey by
  // storey the columns and walls, the beams, the slabs.
  function growthSequence() {
    if (state.sequence) return state.sequence;
    const floors = state.levels.filter((level) => level.low_m != null).map((level) => level.low_m);
    state.sequence = Stage.constructionSequence(state.allRecords.map((record) => {
      const bounds = record.bounds;
      return {
        family: record.family,
        group: record.group,
        z0: bounds ? bounds.min[2] : NaN,
        z1: bounds ? bounds.max[2] : NaN,
        x: bounds ? (bounds.min[0] + bounds.max[0]) / 2 : 0,
        y: bounds ? (bounds.min[1] + bounds.max[1]) / 2 : 0
      };
    }), floors);
    return state.sequence;
  }

  // Whether the growth animation has put the member in place yet.
  function placed(record) {
    if (!state.grow.active || state.grow.t >= 1) return true;
    return growthSequence().at[record.index] <= state.grow.t;
  }

  function fadedOut(record) {
    return Boolean(state.fade && state.fade.alpha <= 0 && record.storeys.indexOf(state.fade.storey) < 0);
  }

  function syncTimeline() {
    if (!dom.timeline) return;
    const tour = state.tour;
    const shown = Boolean(tour) || state.grow.active;
    dom.timeline.hidden = !shown;
    if (dom.growButton) dom.growButton.setAttribute("aria-pressed", String(state.grow.active && !tour));
    if (dom.tourButton) dom.tourButton.setAttribute("aria-pressed", String(Boolean(tour)));
    if (!shown) return;
    const k = tour ? tour.t / tour.plan.duration : state.grow.t;
    const playing = tour ? tour.playing : state.grow.playing;
    dom.growRange.value = String(Math.round(k * 1000));
    dom.growPlay.textContent = playing ? "⏸" : "▶";
    const stage = state.grow.active && state.grow.t < 1 ? Stage.stageAt(growthSequence().stages, state.grow.t) : null;
    let label = stage ? stage.label : state.grow.active ? "结构封顶" : "";
    if (tour && !stage) label = tour.label || "";
    dom.growStage.textContent = label;
    dom.growSpeed.hidden = Boolean(tour);
  }

  function startGrowth() {
    if (!state.scene || state.mode !== "webgl2") { showToast("施工生长需要 WebGL 渲染"); return false; }
    if (state.tour) stopShow();
    stopTween();
    state.grow.active = true;
    state.grow.t = 0;
    state.grow.playing = true;
    state.grow.last = 0;
    syncTimeline();
    runGrowth();
    return true;
  }

  function runGrowth() {
    cancelAnimationFrame(state.grow.raf);
    const step = (now) => {
      const grow = state.grow;
      if (!grow.active || !grow.playing || state.tour) return;
      const dt = grow.last ? Math.min(now - grow.last, 100) : 0;
      grow.last = now;
      grow.t = Math.min(1, grow.t + dt / 1000 / GROW.seconds * grow.speed);
      if (grow.t >= 1) grow.playing = false;
      syncTimeline();
      drawFrame();
      if (grow.playing) grow.raf = requestAnimationFrame(step);
    };
    state.grow.raf = requestAnimationFrame(step);
  }

  function toggleGrowth() {
    const grow = state.grow;
    if (!grow.active) return startGrowth();
    grow.playing = !grow.playing;
    if (grow.playing) {
      if (grow.t >= 1) grow.t = 0;
      grow.last = 0;
      runGrowth();
    }
    syncTimeline();
    return grow.playing;
  }

  // Put the growth at progress k (0..1) and draw it: what the slider and a frame capture do.
  function seekGrowth(k) {
    state.grow.active = true;
    state.grow.t = clamp(Number(k) || 0, 0, 1);
    syncTimeline();
    render();
    return state.grow.t;
  }

  function stopGrowth() {
    cancelAnimationFrame(state.grow.raf);
    state.grow.active = false;
    state.grow.playing = false;
    state.grow.t = 1;
    syncTimeline();
    invalidate();
  }

  // ------------------------------------------------------------------ guided tour and presentation

  // Presentation: the model alone, with the storey banner, the captions and the timeline.
  function setPresent(on) {
    dom.app.classList.toggle("present", Boolean(on));
    resizeCanvas();
    return dom.app.classList.contains("present");
  }

  function setCaption(title, note) {
    if (!dom.tourCaption) return;
    if (!title) { dom.tourCaption.hidden = true; return; }
    const markup = html(title) + (note ? `<small>${html(note)}</small>` : "");
    if (dom.tourCaption.dataset.markup !== markup) {
      dom.tourCaption.dataset.markup = markup;
      dom.tourCaption.innerHTML = markup;
    }
    dom.tourCaption.hidden = false;
  }

  // The member the tour ends on: one with a review finding, the raft before any other.
  function tourTarget() {
    const flagged = state.records.filter((record) => !record.context && record.drawable && record.bounds && record.review.length);
    if (!flagged.length) return null;
    const rank = (record) => (record.family === "raft" ? 0 : record.group === "foundation" ? 1 : 2);
    return flagged.slice().sort((a, b) => rank(a) - rank(b) || b.review.length - a.review.length || a.index - b.index)[0];
  }

  // The guided tour on one clock: the building grows, the camera goes round it, the storeys
  // come apart and close again, the other storeys fade and the camera lands on the member with
  // the review finding, its card open. Every moment of it follows from the time alone
  // (seekTour), so that a recording can step through it frame by frame.
  function startTour(options) {
    if (!state.scene || state.mode !== "webgl2") { showToast("演示模式需要 WebGL 渲染"); return false; }
    stopShow();
    stopTween();
    const settings = options || {};
    selectObject(null);
    state.isolateIds = null;
    state.focusedId = null;
    if (dom.explodeToggle) dom.explodeToggle.checked = false;
    goStorey("", { animate: false, fit: false });
    if (settings.present !== false) setPresent(true);
    dom.app.classList.add("touring");
    const target = tourTarget();
    const lengths = Object.assign({}, settings.lengths || {});
    if (!target) { lengths.fly = 0; lengths.hold = lengths.hold == null ? 2 : lengths.hold; }
    const plan = Stage.tourPlan(lengths);
    const size = viewSize();
    syncStates();
    const whole = Engine.mergeBounds(state.visible.map((record) => record.bounds));
    const preset = Engine.VIEW_PRESETS.iso_sw;
    let zoom = Infinity;
    for (let step = 0; step < 16; step += 1) {
      zoom = Math.min(zoom, Engine.fitCamera({ azimuth: preset.azimuth + step * Math.PI / 8, elevation: 0.5, target: [0, 0, 0], zoom: 1, pan: [0, 0] }, whole, size[0], size[1], 0.8, null).zoom);
    }
    const centre = [0, 1, 2].map((axis) => (whole.min[axis] + whole.max[axis]) / 2);
    const tour = {
      plan: plan, t: 0, playing: true, last: 0, raf: 0, target: target, storey: "", label: "",
      azimuth: preset.azimuth, zoom: zoom, centre: centre, landing: null, gap: 5, apart: null
    };
    // the camera that holds the building with its storeys apart
    const top = Math.max(...state.visible.map((record) => record.storeyIndex)) * tour.gap;
    tour.apart = Engine.fitCamera({ azimuth: preset.azimuth + 0.9, elevation: 0.5, target: centre, zoom: 1, pan: [0, 0] },
      { min: whole.min, max: [whole.max[0], whole.max[1], whole.max[2] + top] }, size[0], size[1], 0.84, null);
    if (target) {
      const levels = railLevels();
      const home = levels.find((level) => target.storeys.indexOf(level.id) >= 0);
      tour.storey = home ? home.id : "";
      const members = tour.storey ? state.visible.filter((record) => record.storeys.indexOf(tour.storey) >= 0) : state.visible;
      const box = Engine.mergeBounds(members.map((record) => record.bounds)) || whole;
      tour.landing = Engine.fitCamera({ azimuth: preset.azimuth + 0.9, elevation: 0.66, target: centre, zoom: 1, pan: [0, 0] }, box, size[0], size[1], 0.74, { right: Math.min(360, size[0] * 0.3) });
    }
    state.tour = tour;
    seekTour(0);
    playTour();
    return true;
  }

  function playTour() {
    const tour = state.tour;
    if (!tour) return;
    if (tour.t >= tour.plan.duration) tour.t = 0;
    tour.playing = true;
    tour.last = 0;
    cancelAnimationFrame(tour.raf);
    const step = (now) => {
      if (state.tour !== tour || !tour.playing) return;
      const dt = tour.last ? Math.min(now - tour.last, 100) : 0;
      tour.last = now;
      seekTour(tour.t + dt / 1000);
      if (tour.t >= tour.plan.duration) { tour.playing = false; syncTimeline(); return; }
      tour.raf = requestAnimationFrame(step);
    };
    tour.raf = requestAnimationFrame(step);
    syncTimeline();
  }

  function pauseTour() {
    if (!state.tour) return;
    state.tour.playing = false;
    cancelAnimationFrame(state.tour.raf);
    syncTimeline();
  }

  // The tour at time t (seconds): storey filter, growth, exploded gap, selection, camera, caption.
  function seekTour(time) {
    const tour = state.tour;
    if (!tour) return null;
    tour.t = clamp(Number(time) || 0, 0, tour.plan.duration);
    const at = Stage.tourAt(tour.plan, tour.t);
    const k = at.k;
    const ease = Stage.smooth(k);
    const orbit = (azimuth, elevation) => ({ azimuth: azimuth, elevation: elevation, target: tour.centre.slice(), zoom: tour.zoom, pan: [0, 0] });
    const blend = (from, to, share) => ({
      azimuth: from.azimuth + (to.azimuth - from.azimuth) * share,
      elevation: from.elevation + (to.elevation - from.elevation) * share,
      target: from.target.map((value, axis) => value + (to.target[axis] - value) * share),
      zoom: Math.exp(Math.log(from.zoom) + (Math.log(to.zoom) - Math.log(from.zoom)) * share),
      pan: from.pan.map((value, axis) => value + (to.pan[axis] - value) * share)
    });
    const start = tour.azimuth;
    const swing = 0.9;
    let grow = 1; let gap = 0; let storey = ""; let fade = null; let selected = null; let camera;
    let caption = ""; let note = "";
    if (at.id === "grow") {
      grow = k;
      camera = orbit(start + swing * k, 0.5);
      const stage = Stage.stageAt(growthSequence().stages, k);
      caption = "施工模拟 · 按工序逐层生长";
      note = stage ? stage.label + " · 基础 → 柱墙 → 梁 → 板" : "基础 → 柱墙 → 梁 → 板";
    } else if (at.id === "orbit") {
      camera = orbit(start + swing + Math.PI * 2 * ease, 0.5 - 0.14 * Math.sin(Math.PI * k));
      const members = state.records.filter((record) => !record.context).length;
      caption = "整栋结构模型";
      note = `${members} 个构件 · ${railLevels().length} 层 · 由结构施工图自动建模`;
    } else if (at.id === "explode") {
      const open = k < 0.35 ? Stage.smooth(k / 0.35) : k > 0.7 ? Stage.smooth((1 - k) / 0.3) : 1;
      gap = open * tour.gap;
      camera = blend(orbit(start + swing, 0.5), tour.apart, open);
      caption = "楼层分解";
      note = "全景与单层自由切换 · 每层可单独查看";
    } else if (at.id === "fly") {
      camera = blend(orbit(start + swing, 0.5), tour.landing, ease);
      // the other storeys fade away during the first half of the flight
      if (tour.storey) {
        const left = Math.max(0, 1 - k / 0.5);
        if (left > 0) fade = { storey: tour.storey, alpha: Math.round(Stage.smooth(left) * 250) };
        else storey = tour.storey;
      }
      caption = "定位审查问题";
      note = tour.target ? pinLabel(tour.target) : "";
    } else {
      storey = tour.storey;
      camera = tour.landing || orbit(start + swing, 0.5);
      selected = tour.target ? tour.target.object.scene_object_id : null;
      caption = tour.target ? Card.titleOf(tour.target.object) + " · 审查问题" : "演示结束";
      note = tour.target ? "问题标注 → 信息卡 → 在图纸中查看" : "";
    }
    if (currentStorey() !== (storey || null) || storeyMode() === "custom") {
      storeyBoxes().forEach((box) => { box.checked = storey ? box.dataset.storey === storey : true; });
      syncStates();
      syncStage();
    }
    state.fade = fade;
    state.grow.active = grow < 1;
    state.grow.t = grow;
    state.explodeOverride = gap;
    if ((state.selectedId || null) !== selected) selectObject(selected);
    Object.assign(state.camera, camera);
    tour.label = caption;
    setCaption(caption, note);
    syncTimeline();
    drawFrame();
    return { id: at.id, k: k, t: tour.t };
  }

  // Ends the tour, the growth and the presentation; what the tour left on screen stays.
  function stopShow() {
    const tour = state.tour;
    if (tour) cancelAnimationFrame(tour.raf);
    state.tour = null;
    state.fade = null;
    state.explodeOverride = null;
    cancelAnimationFrame(state.grow.raf);
    state.grow.active = false;
    state.grow.playing = false;
    state.grow.t = 1;
    setCaption("");
    syncTimeline();
    if (dom.app.classList.contains("present") || dom.app.classList.contains("touring")) {
      dom.app.classList.remove("touring");
      setPresent(false);
    }
    if (tour && state.scene) { syncStates(); syncStage(); updateRuntime(); }
    invalidate();
  }

  // ------------------------------------------------------------------ screenshots

  // The view at `width` pixels across (the canvas keeps its shape), drawn again at that size with
  // the overlay on top: {canvas, width, height}. The picture on screen is put back afterwards.
  function captureCanvas(width) {
    const size = viewSize();
    const limit = state.gl && state.gl.gl ? Math.min(8192, state.gl.gl.getParameter(state.gl.gl.MAX_RENDERBUFFER_SIZE) || 4096) : 8192;
    const wanted = Math.min(width > 0 ? width : 3840, limit, Math.floor(limit * size[0] / Math.max(size[0], size[1])));
    const ratio = Math.max(1, wanted / size[0]);
    const out = document.createElement("canvas");
    out.width = Math.round(size[0] * ratio);
    out.height = Math.round(size[1] * ratio);
    const pen = out.getContext("2d");
    if (state.mode === "webgl2") {
      state.quality.locked = true;
      state.quality.moving = false;
      state.gl.resize(size[0], size[1], ratio);
      dom.overlay.width = out.width;
      dom.overlay.height = out.height;
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      drawWebgl();
      pen.drawImage(dom.canvas, 0, 0, out.width, out.height);
      pen.drawImage(dom.overlay, 0, 0, out.width, out.height);
      state.quality.locked = false;
      resizeCanvas();
    } else {
      pen.drawImage(dom.canvas, 0, 0, out.width, out.height);
    }
    return { canvas: out, width: out.width, height: out.height };
  }

  // The high-resolution screenshot: a download when the viewer is its own page; handed to the
  // host ("cdm-shower3d-screenshot" with a PNG data URL) when it is embedded, where a sandboxed
  // frame may not download.
  function exportScreenshot(width) {
    if (!state.scene) return null;
    const shot = captureCanvas(width);
    const level = levelOf(currentStorey());
    const name = "3d_" + (level ? level.short.replace(/[^0-9.-]/g, "") : "all") + "_" + shot.width + "x" + shot.height + ".png";
    const url = shot.canvas.toDataURL("image/png");
    const info = { type: "cdm-shower3d-screenshot", name: name, width: shot.width, height: shot.height };
    state.outbox.push(info);
    state.outboxTotal += 1;
    if (state.outbox.length > 64) state.outbox.shift();
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(Object.assign({ data_url: url }, info), "*");
    } else {
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
    }
    showToast(`已导出截图 ${shot.width}×${shot.height}`);
    return info;
  }

  // ------------------------------------------------------------------ QA surface

  // What the automated viewer check (cadh_eval/harness/qa3d_viewer.mjs) drives. Read-only apart
  // from the camera, the filters and the selection, which a user could change the same way.
  function setFilter(spec) {
    const options = spec || {};
    if (options.families) {
      const wanted = new Set(options.families);
      dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => { box.checked = wanted.has(box.dataset.family); });
      syncGroupHeads();
    }
    if (options.groups) {
      const wanted = new Set(options.groups);
      dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => { box.checked = wanted.has(box.dataset.group); });
      syncGroupHeads();
    }
    if (options.indicative !== undefined && dom.indicativeToggle) dom.indicativeToggle.checked = Boolean(options.indicative);
    if (options.storeys) {
      const wanted = new Set(options.storeys);
      dom.storeyToggles.querySelectorAll("input.storey-box").forEach((box) => { box.checked = wanted.has(box.dataset.storey); });
    }
    if (options.ids !== undefined) state.isolateIds = options.ids ? new Set(options.ids) : null;
    syncStates();
    syncStage();
    return state.visible.length;
  }

  function showAll() {
    dom.layerToggles.querySelectorAll("input[data-family]").forEach((box) => { box.checked = true; });
    syncGroupHeads();
    if (dom.indicativeToggle && !dom.indicativeToggle.checked) { dom.indicativeToggle.checked = true; renderLegend(); }
    dom.storeyToggles.querySelectorAll("input.storey-box").forEach((box) => { box.checked = true; });
    dom.contextToggle.checked = true;
    state.isolateIds = null;
    state.focusedId = null;
    state.section.enabled = false;
    dom.sectionEnable.checked = false;
    dom.sectionControls.classList.remove("enabled");
    if (dom.explodeToggle) dom.explodeToggle.checked = false;
    if (state.tour || state.grow.active || dom.app.classList.contains("present")) stopShow();
    syncStates();
    syncStage();
    return state.visible.length;
  }

  // A client point where the object is the front-most thing drawn, taken from the id image.
  function screenPoint(id) {
    const record = state.byId.get(id);
    if (!record) return { status: "unknown" };
    if (state.mode !== "webgl2") return { status: "no_webgl" };
    // The resting picture, with every marker: a frame drawn while the camera moved may have
    // left some out, and the point must stay clear of all of them.
    for (let pass = 0; pass < 2 && state.pinsPartial; pass += 1) render();
    syncStates();
    if (!record.drawable || state.visible.indexOf(record) < 0) return { status: "hidden" };
    const image = state.gl.pickImage(frameInfo());
    if (!image) return { status: "no_pick" };
    const want = Engine.encodePickColor(record.index);
    const xs = [];
    const ys = [];
    const pixels = image.pixels;
    let x0 = 0; let x1 = image.width - 1; let y0 = 0; let y1 = image.height - 1;
    const bounds = displayBounds(record);
    if (bounds) {
      const corners = Engine.boundsCorners(bounds).map(project);
      x0 = Math.max(0, Math.floor(Math.min(...corners.map((p) => p[0]))) - 2);
      x1 = Math.min(image.width - 1, Math.ceil(Math.max(...corners.map((p) => p[0]))) + 2);
      y0 = Math.max(0, Math.floor(Math.min(...corners.map((p) => p[1]))) - 2);
      y1 = Math.min(image.height - 1, Math.ceil(Math.max(...corners.map((p) => p[1]))) + 2);
    }
    const matches = (x, y) => {
      if (x < 0 || y < 0 || x >= image.width || y >= image.height) return false;
      const at = ((image.height - 1 - y) * image.width + x) * 4;
      return pixels[at] === want[0] && pixels[at + 1] === want[1] && pixels[at + 2] === want[2];
    };
    for (let y = y0; y <= y1; y += 1) {
      for (let x = x0; x <= x1; x += 1) {
        if (matches(x, y)) { xs.push(x); ys.push(y); }
      }
    }
    if (!xs.length) return { status: x1 < 0 || y1 < 0 || x0 >= image.width || y0 >= image.height ? "off_screen" : "occluded" };
    const cx = xs.reduce((sum, value) => sum + value, 0) / xs.length;
    const cy = ys.reduce((sum, value) => sum + value, 0) / ys.length;
    // Nearest to the middle of what shows, interior pixels first; a point another object's
    // finding pin or a floating panel would take is passed over.
    const rect = dom.canvas.getBoundingClientRect();
    const scored = xs.map((x, index) => {
      const y = ys[index];
      const inner = matches(x - 1, y) && matches(x + 1, y) && matches(x, y - 1) && matches(x, y + 1);
      return { x: x, y: y, inner: inner, score: (x - cx) * (x - cx) + (y - cy) * (y - cy) + (inner ? 0 : 1e6) };
    }).sort((a, b) => a.score - b.score);
    let blocked = "";
    for (let index = 0; index < scored.length && index < 400; index += 1) {
      const item = scored[index];
      const px = item.x + 0.5;
      const py = item.y + 0.5;
      if (state.pins.some((pin) => pin.record !== record && Math.hypot(pin.x - px, pin.y - py) <= pin.r + 4)) { blocked = "under_pin"; continue; }
      if (document.elementFromPoint(rect.left + px, rect.top + py) !== dom.canvas) { blocked = "covered"; continue; }
      return { status: "ok", x: rect.left + px, y: rect.top + py, pixels: xs.length, interior: item.inner };
    }
    return { status: blocked || "occluded", pixels: xs.length };
  }

  function domCard() {
    const rows = {};
    dom.selectionCard.querySelectorAll("[data-field]").forEach((node) => {
      rows[node.dataset.field] = { present: node.dataset.present === "1", text: node.textContent.trim().slice(0, 2000) };
    });
    return rows;
  }

  function selectionInfo() {
    const record = state.byId.get(state.selectedId);
    if (!record) return { id: null, title: dom.selectionTitle.textContent, card_open: !dom.infoCard.hidden };
    const model = Card.cardModel(record.object, cardContext(record));
    return {
      id: state.selectedId,
      title: dom.selectionTitle.textContent,
      card_open: !dom.infoCard.hidden,
      family: record.family,
      completeness: Card.cardCompleteness(model),
      fields: model.fields.map((field) => ({ key: field.key, label: field.label, present: field.present, value: field.value })),
      dom: domCard(),
      source_jump: Card.sourceJump(record.object, "")
    };
  }

  function orbit(durationMs) {
    const duration = durationMs || 3000;
    return new Promise((resolve) => {
      const gaps = [];
      const scales = [];
      let cpu = 0;
      let last = 0;
      let begun = 0;
      const step = (now) => {
        if (!begun) { begun = now; last = now; }
        else { gaps.push(now - last); last = now; }
        state.camera.azimuth += 0.02;
        const started = performance.now();
        drawFrame();
        cpu += performance.now() - started;
        scales.push(state.quality.scale);
        if (now - begun < duration) requestAnimationFrame(step);
        else {
          const sorted = gaps.slice().sort((a, b) => a - b);
          const elapsed = now - begun;
          resolve({
            frames: gaps.length,
            elapsed_ms: elapsed,
            fps: gaps.length ? gaps.length / elapsed * 1000 : 0,
            frame_ms_median: sorted.length ? sorted[Math.floor(sorted.length / 2)] : null,
            frame_ms_p95: sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] : null,
            frame_ms_max: sorted.length ? sorted[sorted.length - 1] : null,
            cpu_ms_mean: gaps.length ? cpu / (gaps.length + 1) : null,
            render_scale_mean: scales.reduce((sum, value) => sum + value, 0) / scales.length,
            render_scale_min: Math.min(...scales),
            edges_while_moving: !(state.gl && state.gl.info.software) && dom.edgeToggle.checked,
            offscreen_scale: state.gl && state.gl.info.software ? state.quality.softScale : 1
          });
        }
      };
      requestAnimationFrame(step);
    });
  }

  // Frames drawn back to back with a GPU flush after each: the cost of one frame without vsync.
  // With `moving` the frames are drawn the way they are while the camera moves (a software GL
  // then leaves the edges out and draws at the reduced resolution).
  function renderSync(count, moving) {
    const times = [];
    state.quality.locked = true;
    state.quality.moving = Boolean(moving);
    if (state.mode === "webgl2") setRenderScale(1);
    for (let index = 0; index < (count || 30); index += 1) {
      state.camera.azimuth += 0.02;
      const started = performance.now();
      drawFrame();
      if (state.gl) state.gl.finish();
      times.push(performance.now() - started);
    }
    state.quality.locked = false;
    state.quality.moving = false;
    const sorted = times.slice().sort((a, b) => a - b);
    const mean = times.reduce((sum, value) => sum + value, 0) / times.length;
    return { frames: times.length, mean_ms: mean, median_ms: sorted[Math.floor(sorted.length / 2)], max_ms: sorted[sorted.length - 1], fps: 1000 / mean };
  }

  // Object ids present in the id image and how many pixels each one covers.
  function census() {
    if (state.mode !== "webgl2") return null;
    syncStates();
    const image = state.gl.pickImage(frameInfo());
    if (!image) return null;
    const counts = new Map();
    const pixels = image.pixels;
    for (let at = 0; at < pixels.length; at += 4) {
      const index = Engine.decodePickColor(pixels[at], pixels[at + 1], pixels[at + 2]);
      if (index >= 0) counts.set(index, (counts.get(index) || 0) + 1);
    }
    const out = {};
    counts.forEach((count, index) => {
      const record = state.allRecords[index];
      if (record) out[record.object.scene_object_id] = count;
    });
    return out;
  }

  // Scripted search, the same path as typing into the search box.
  function searchFor(text, isolate) {
    dom.search.value = text || "";
    renderObjectList();
    const rows = listedRecords();
    if (isolate && text && rows.length) {
      state.isolateIds = new Set(rows.map((record) => record.object.scene_object_id));
      fitVisible();
    }
    return rows.map((record) => record.object.scene_object_id);
  }

  window.CDM_IR_3D_QA = {
    version: VIEWER_VERSION,
    ready: () => Boolean(state.scene && state.timings.ready_ms != null),
    renderer: () => ({ mode: state.mode, error: state.glError, info: state.gl ? state.gl.info : null }),
    timings: () => Object.assign({}, state.timings),
    stats: () => ({
      objects: state.allRecords.length,
      visible: state.visible.length,
      drawable: state.allRecords.filter((record) => record.drawable).length,
      assumed: state.buffers ? state.buffers.assumedCount : 0,
      triangles: state.buffers ? state.buffers.triangleCount : 0,
      boxes: state.buffers ? state.buffers.boxCount : 0,
      merged_vertices: state.buffers ? state.buffers.vertexCount : 0,
      chunks: state.buffers ? state.buffers.chunks.length : 0,
      geometry_bytes: state.buffers ? state.buffers.byteLength : 0,
      bounds: state.buffers && state.buffers.bounds ? { min: state.buffers.bounds.min.slice(), max: state.buffers.bounds.max.slice() } : null,
      gl: state.gl ? Object.assign({}, state.gl.stats) : null,
      heap_bytes: performance.memory ? performance.memory.usedJSHeapSize : null,
      storeys: state.storeyModel.storeys.map((storey) => ({ id: storey.id, label: storey.label })),
      families: [...new Set([...dom.layerToggles.querySelectorAll("input[data-family]")].map((box) => box.dataset.family))],
      groups: [...new Set([...dom.layerToggles.querySelectorAll("input[data-family]")].map((box) => box.dataset.group))],
      indicative: state.allRecords.filter((record) => record.indicative).length
    }),
    objects: () => state.allRecords.map((record) => ({
      id: record.object.scene_object_id, label: Card.titleOf(record.object), family: record.family,
      storeys: record.storeys, drawable: record.drawable, context: record.context,
      review: record.review.length, assembly: record.assembly.length,
      group: record.group, indicative: Boolean(record.indicative)
    })),
    // The category rows as the panel shows them: family, layer group, layer token, label, state.
    layers: () => [...dom.layerToggles.querySelectorAll("input[data-family]")].map((box) => ({
      family: box.dataset.family, group: box.dataset.group, layer: box.dataset.layer,
      label: box.closest("label").querySelector("span").textContent, group_label: Card.groupInfo(box.dataset.group).label,
      color: Card.familyInfo(box.dataset.family).color, checked: box.checked,
      count: Number(box.closest("label").querySelector(".count").textContent)
    })),
    legend: () => ({
      shown: Boolean(dom.canvasLegend && !dom.canvasLegend.hidden),
      items: dom.canvasLegend ? [...dom.canvasLegend.querySelectorAll(".legend-item")].map((node) => node.textContent.replace(/\s+/g, " ").trim()) : [],
      indicative: { count: state.allRecords.filter((record) => record.indicative).length, shown: indicativeShown(), tag: Card.INDICATIVE_TAG }
    }),
    setIndicative: (shown) => { setIndicativeShown(shown); syncStates(); return state.visible.length; },
    toggleIndicative: () => { const button = dom.canvasLegend && dom.canvasLegend.querySelector("[data-indicative-toggle]"); if (!button) return null; button.click(); syncStates(); return indicativeShown(); },
    // What the renderer was told about one member: flags, alpha (0..255), style bits.
    renderState: (id) => {
      const record = state.byId.get(id);
      if (!record) return null;
      syncStates();
      const shown = state.visible.indexOf(record) >= 0;
      const at = record.index * 4;
      const bytes = state.stateBytes;
      return state.mode === "webgl2" && bytes
        ? { shown: shown, flags: bytes[at], alpha: bytes[at + 1], style: bytes[at + 3], indicative: Boolean(bytes[at + 3] & 1), depth_rank: (bytes[at + 3] >> 1) & 3 }
        : { shown: shown, flags: null, alpha: record.indicative ? INDICATIVE_ALPHA : 255, style: record.style, indicative: Boolean(record.indicative), depth_rank: record.depthRank };
    },
    viewInset: () => viewInset(),
    // Bounds of what shows, projected to client pixels: where a fitted view put the model.
    visibleBox: () => {
      syncStates();
      const bounds = visibleBounds();
      if (!bounds) return null;
      const rect = dom.canvas.getBoundingClientRect();
      const points = Engine.boundsCorners(bounds).map(project);
      return { left: rect.left + Math.min(...points.map((p) => p[0])), right: rect.left + Math.max(...points.map((p) => p[0])), top: rect.top + Math.min(...points.map((p) => p[1])), bottom: rect.top + Math.max(...points.map((p) => p[1])) };
    },
    softwareMotion: (options) => { if (options) Object.assign(state.quality, { softScale: options.scale == null ? state.quality.softScale : options.scale, softOverlay: options.overlay == null ? state.quality.softOverlay : options.overlay === "review" ? "review" : Boolean(options.overlay) }); return { scale: state.quality.softScale, overlay: state.quality.softOverlay }; },
    parts: (id) => { const record = state.byId.get(id); return record ? Engine.objectPrisms(record.object).prisms.map((prism) => ({ role: prism.role || "", ring: prism.ring, z0: prism.z0, z1: prism.z1 })) : null; },
    camera: () => JSON.parse(JSON.stringify(state.camera)),
    setView: (name) => setView(name, { animate: false }),
    setCamera: (azimuth, elevation) => { stopTween(); state.camera.azimuth = azimuth; state.camera.elevation = elevation; fitVisible(); return true; },
    fit: () => { fitVisible(); return true; },
    showAll: showAll,
    setFilter: setFilter,
    setSection: (min, max) => {
      state.section.enabled = Boolean(min && max);
      if (min && max) { state.section.min = min.slice(); state.section.max = max.slice(); }
      dom.sectionEnable.checked = state.section.enabled;
      dom.sectionControls.classList.toggle("enabled", state.section.enabled);
      describeSection();
      render();
      return state.section.bounds;
    },
    screenPoint: screenPoint,
    pickAt: (x, y) => { const rect = dom.canvas.getBoundingClientRect(); const record = recordAt(x - rect.left, y - rect.top); return record ? record.object.scene_object_id : null; },
    select: (id) => { selectObject(id); return selectionInfo(); },
    focus: (id) => { focusRecord(id); return true; },
    selection: selectionInfo,
    openSource: () => { const record = state.byId.get(state.selectedId); return record ? openSource(record, "") : null; },
    lastSourceJump: () => state.lastSourceJump || null,
    setFindings: (findings) => { state.hostFindings = findings || []; indexFindings(); renderFindingList(); renderSelectionCard(); render(); return state.allRecords.filter((record) => record.review.length).length; },
    pins: () => {
      for (let pass = 0; pass < 2 && state.pinsPartial; pass += 1) render();
      return state.pins.map((pin) => ({ x: pin.x, y: pin.y, id: pin.record.object.scene_object_id, kind: pin.kind }));
    },
    render: () => { render(); return true; },
    orbit: orbit,
    renderSync: renderSync,
    census: census,
    search: searchFor,
    visibleIds: () => { syncStates(); return state.visible.filter((record) => record.drawable).map((record) => record.object.scene_object_id); },
    prisms: (id) => { const record = state.byId.get(id); return record ? Engine.objectPrisms(record.object).prisms.map((prism) => ({ ring: prism.ring, z0: prism.z0, z1: prism.z1 })) : null; },
    project: (point) => { const rect = dom.canvas.getBoundingClientRect(); const at = project(point); return [rect.left + at[0], rect.top + at[1], at[2]]; },
    canvasRect: () => { const rect = dom.canvas.getBoundingClientRect(); return [rect.left, rect.top, rect.width, rect.height]; },
    outbox: () => state.outbox.slice(),
    outboxTotal: () => state.outboxTotal,
    frame: (id, fill) => { const record = state.byId.get(id); if (!record || !record.bounds) return false; stopTween(); applyFitBounds(displayBounds(record), fill || 0.4, false); render(); return true; },
    // ---- 2.2: storeys, look, growth, tour, screenshots
    // The switcher: its storeys lowest first, which one shows alone ("" for the whole building).
    storeys: () => ({
      mode: storeyMode(),
      current: currentStorey() || "",
      banner: dom.stageBanner && !dom.stageBanner.hidden ? dom.stageBanner.textContent.replace(/\s+/g, " ").trim() : "",
      rail: dom.storeyRail && !dom.storeyRail.hidden ? [...dom.storeyRail.querySelectorAll("button[data-storey]")].map((button) => ({ storey: button.dataset.storey, text: button.textContent.trim(), pressed: button.getAttribute("aria-pressed") === "true" })) : [],
      levels: railLevels().map((level) => ({ id: level.id, name: level.name, short: level.short, low_m: level.low_m, high_m: level.high_m, foundation: level.foundation })),
      ghost: state.ghost,
      ghosts: state.ghosts.length
    }),
    goStorey: (id, options) => { const done = goStorey(id, Object.assign({ animate: false }, options || {})); render(); return done; },
    stepStorey: (delta) => { stopTween(); const done = stepStorey(delta); return done ? currentStorey() || "" : null; },
    setGhost: (on) => { state.ghost = Boolean(on); const box = document.getElementById("storey-ghost"); if (box) box.checked = state.ghost; render(); return state.ghosts.length; },
    storeyOfDrawing: (drawingId) => storeyForDrawing(drawingId),
    resolveStorey: (token) => resolveStorey(token),
    look: () => ({ palette: state.palette, sky: skyLook(), effects: effectsOn(), gpu_effects: Boolean(state.gl && state.gl.info.effects), qa_mode: qaMode(), fx: state.gl && state.gl.stats.fx ? Object.assign({}, state.gl.stats.fx) : null, shadow_passes: state.gl ? state.gl.stats.shadow_passes || 0 : 0 }),
    setLook: (options) => {
      const wanted = options || {};
      if (wanted.palette) state.palette = wanted.palette === "category" ? "category" : "structural";
      if (wanted.effects !== undefined && dom.fxToggle) dom.fxToggle.checked = Boolean(wanted.effects);
      if (wanted.qa !== undefined && dom.qaToggle) dom.qaToggle.checked = Boolean(wanted.qa);
      if (wanted.grid !== undefined && dom.gridToggle) dom.gridToggle.checked = Boolean(wanted.grid);
      if (wanted.findings !== undefined) dom.findingToggle.checked = Boolean(wanted.findings);
      if (wanted.edges !== undefined) dom.edgeToggle.checked = Boolean(wanted.edges);
      applyLook();
      render();
      return { palette: state.palette, sky: skyLook(), effects: effectsOn(), qa_mode: qaMode() };
    },
    // The axis grid as derived from the members, or null when they name no axes.
    grid: () => { const grid = sceneGrid(); return grid ? { x: grid.x, y: grid.y, span: grid.span, basis: grid.basis } : null; },
    setExplode: (gap) => {
      const value = Math.max(0, Number(gap) || 0);
      if (dom.explodeRange && value > 0) dom.explodeRange.value = String(value);
      if (dom.explodeToggle) dom.explodeToggle.checked = value > 0;
      syncStates();
      applyFitBounds(visibleBounds());
      updateRuntime();
      return explodeGap();
    },
    growth: {
      stages: () => growthSequence().stages.map((stage) => Object.assign({}, stage)),
      start: () => startGrowth(),
      seek: (k) => { state.grow.playing = false; return seekGrowth(k); },
      stop: () => { stopGrowth(); render(); return true; },
      state: () => ({ active: state.grow.active, t: state.grow.t, playing: state.grow.playing, placed: state.visible.filter((record) => record.drawable && placed(record)).length, visible: state.visible.length })
    },
    tour: {
      start: (options) => { const done = startTour(options); if (done && options && options.paused) pauseTour(); return done ? { duration: state.tour.plan.duration, segments: state.tour.plan.segments, target: state.tour.target ? state.tour.target.object.scene_object_id : null, storey: state.tour.storey } : null; },
      seek: (time) => { pauseTour(); const at = seekTour(time); updateRuntime(); return at; },
      play: () => { playTour(); return Boolean(state.tour); },
      stop: () => { stopShow(); render(); return true; },
      state: () => (state.tour ? { t: state.tour.t, playing: state.tour.playing, duration: state.tour.plan.duration, caption: dom.tourCaption && !dom.tourCaption.hidden ? dom.tourCaption.textContent : "" } : null)
    },
    present: (on) => { const now = setPresent(on); dom.app.classList.toggle("clean", on === "clean"); return now; },
    // A picture of the view at `width` pixels across: its size, and the PNG when asked for.
    capture: (width, withData) => { const shot = captureCanvas(width); const url = shot.canvas.toDataURL("image/png"); return { width: shot.width, height: shot.height, bytes: Math.round(url.length * 0.75), data_url: withData ? url : undefined }; },
    hostMessage: (data) => { onHostCamera({ source: window.parent, data: data }); return state.outbox.slice(-1)[0] || null; },
    // The handful of internals older QA scripts drove through a patched copy of this file.
    legacy: {
      state: state,
      fit: () => fitVisible(),
      render: () => render(),
      visibleRecords: () => visibleRecords(),
      project: (point) => project(point),
      hitRegions: () => state.hitRegions,
      inPath: (path, x, y) => ctx.isPointInPath(path, x, y),
      canvasRect: () => { const rect = dom.canvas.getBoundingClientRect(); return [rect.left, rect.top, rect.width, rect.height]; },
      selection: () => ({ id: state.selectedId, title: dom.selectionTitle.textContent })
    }
  };

  boot();
})();
