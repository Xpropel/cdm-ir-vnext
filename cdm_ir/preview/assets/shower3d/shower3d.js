(function () {
  "use strict";

  const Core = window.CDMIR3D;
  const LAYER_IDS = ["walls", "openings", "beams", "columns", "slabs", "other"];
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
  const dom = {
    app: document.getElementById("app"),
    canvas: document.getElementById("viewport"),
    sceneSelect: document.getElementById("scene-select"),
    storeySelect: document.getElementById("storey-select"),
    sectionStorey: document.getElementById("section-storey"),
    explodeToggle: document.getElementById("explode-toggle"),
    disciplineFilters: document.getElementById("discipline-filters"),
    contextToggle: document.getElementById("context-toggle"),
    dimensionToggle: document.getElementById("dimension-toggle"),
    fitButton: document.getElementById("fit-button"),
    search: document.getElementById("object-search"),
    shardBanner: document.getElementById("shard-banner"),
    emptyScene: document.getElementById("empty-scene"),
    omissionsSection: document.getElementById("omissions-section"),
    title: document.getElementById("scene-title"),
    summary: document.getElementById("scene-summary"),
    badges: document.getElementById("scene-badges"),
    objectList: document.getElementById("object-list"),
    selectionTitle: document.getElementById("selection-title"),
    selectionSubtitle: document.getElementById("selection-subtitle"),
    selectionCard: document.getElementById("selection-card"),
    omissionList: document.getElementById("omission-list"),
    loading: document.getElementById("loading"),
    error: document.getElementById("error"),
    statusLeft: document.getElementById("status-left"),
    statusRight: document.getElementById("status-right")
  };

  const ctx = dom.canvas.getContext("2d");
  const COLORS = {
    solidArchitecture: "#55b9d7",
    solidStructure: "#7f91e8",
    outline: "#f7b955",
    conflicted: "#ff5868",
    void: "#57dfcf",
    omitted: "#9a6477",
    context: "#596777",
    selected: "#fff19a",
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
    boxSelect: false,
    marquee: null,
    records: [],
    hitRegions: [],
    camera: { azimuth: -0.78, elevation: 0.58, target: [0, 0, 0], zoom: 40, pan: [0, 0] },
    drag: null,
    needsFit: true,
    loadToken: 0,
    syncingFacets: false,
    loadedShards: [],
    wideScope: false,
    parentScope: "",
    lod: null
  };

  async function boot() {
    try {
      if (!Core || Core.VERSION !== "1.1.0") throw new Error("3D_Shower 本地核心资产版本不匹配");
      state.manifest = window.CDM_IR_3D_MANIFEST || await fetchJson("manifest.json");
      validateManifest(state.manifest);
      renderSceneOptions();
      renderFacetControls();
      applyUrlControls();
      bindEvents();
      if (!state.manifest.scenes.length) {
        showEmptyViewer();
        postToParent({ type: "cdm-shower3d-ready" });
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
      postToParent(Object.assign({ type: "cdm-shower3d-ready" }, updateRuntime()));
    } catch (error) {
      showError(error);
    }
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
    const layers = params.get("layers") || "";
    if (storey && [...dom.storeySelect.options].some((option) => option.value === storey)) {
      dom.storeySelect.value = storey;
    }
    if (discipline) {
      [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")].forEach((box) => {
        box.checked = box.value === discipline;
      });
    }
    if (layers) {
      const enabled = new Set(layers.split(",").map((item) => item.trim()).filter(Boolean));
      LAYER_IDS.forEach((id) => {
        const box = document.getElementById("layer-" + id);
        if (box) box.checked = enabled.has(id);
      });
    }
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
    const scene = await fetchScene(entry);
    if (token !== state.loadToken) return;
    if (scene.scene_id !== entry.scene_id || scene.content_hash !== entry.content_hash) throw new Error("scene.data.js 与根 manifest 不一致");
    state.scene = scene;
    state.sceneEntry = entry;
    state.wideScope = false;
    state.parentScope = "";
    state.loadedShards = [entry.scope || scene.request.scope].filter(Boolean);
    state.focusedId = null;
    state.multiIds = null;
    state.marquee = null;
    state.selectedId = isObjectScope(scene.request.scope) && scene.objects.length ? scene.objects[0].scene_object_id : null;
    state.records = buildRecords(scene);
    state.needsFit = true;
    dom.sceneSelect.value = entry.scene_id;
    dom.dimensionToggle.checked = isObjectScope(scene.request.scope);
    if (!(options && options.keepFacets)) syncFacetControls(entry);
    applyLodBudget();
    updateRuntime();
    updateQuery(entry.scene_id);
    renderSidebar();
    resizeCanvas();
    fitVisible();
    dom.loading.hidden = true;
    dom.app.setAttribute("aria-busy", "false");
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
    state.scene = mergeScenes(parts, options.parentScope);
    state.sceneEntry = entries[0];
    state.loadedShards = parts.map((part) => part.entry.scope);
    state.selectedId = null;
    state.focusedId = null;
    state.multiIds = null;
    state.marquee = null;
    state.records = buildRecords(state.scene);
    state.needsFit = true;
    if (entries[0]) dom.sceneSelect.value = entries[0].scene_id;
    if (!(options && options.keepFacets)) syncFacetControls(entries[0]);
    applyLodBudget();
    updateRuntime();
    updateQuery(entries[0] && entries[0].scene_id);
    renderSidebar();
    resizeCanvas();
    fitVisible();
    dom.loading.hidden = true;
    dom.app.setAttribute("aria-busy", "false");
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

  function rangeComplete(value) {
    if (Array.isArray(value) && value.length >= 2) {
      return Number.isFinite(value[0]) && Number.isFinite(value[1]) && value[1] > value[0];
    }
    if (value && typeof value === "object") {
      const bottom = Number(value.bottom_m ?? value.bottom ?? value.z_bottom_m ?? value.z_bottom);
      const top = Number(value.top_m ?? value.top ?? value.z_top_m ?? value.z_top);
      return Number.isFinite(bottom) && Number.isFinite(top) && top > bottom;
    }
    return false;
  }

  function objectHasCompleteZ(object) {
    const geometry = (object && object.geometry) || {};
    return rangeComplete(object && object.display_clip)
      || rangeComplete(geometry.display_z_range_m)
      || rangeComplete(geometry.source_z_range_m)
      || (Number.isFinite(geometry.z_bottom_m) && Number.isFinite(geometry.z_top_m) && geometry.z_top_m > geometry.z_bottom_m)
      || (Number.isFinite(object && object.z_bottom_m) && Number.isFinite(object && object.z_top_m) && object.z_top_m > object.z_bottom_m);
  }

  function cloneForAssumedMesh(object) {
    const geometry = object.geometry ? Object.assign({}, object.geometry) : {};
    if (!rangeComplete(geometry.source_z_range_m)) {
      geometry.source_z_range_m = [0, ASSUMED_STOREY_HEIGHT_M];
    }
    return Object.assign({}, object, { geometry: geometry });
  }

  function postToParent(payload) {
    if (!window.parent || window.parent === window) return;
    window.parent.postMessage(payload, "*");
  }

  function buildRecords(scene) {
    let assumed = false;
    const wrap = (object, context) => {
      const native = Core.meshObject(object);
      if (native.points && native.points.length) {
        return { object: object, context: context, mesh: native };
      }
      if (!objectHasCompleteZ(object)) {
        assumed = true;
        return { object: object, context: context, mesh: Core.meshObject(cloneForAssumedMesh(object)) };
      }
      return { object: object, context: context, mesh: native };
    };
    const primary = scene.objects.map((object) => wrap(object, false));
    const context = scene.context_objects.map((object) => wrap(object, true));
    if (assumed) showShardBanner("假设层高 " + ASSUMED_STOREY_HEIGHT_M.toFixed(1) + " m，非证据");
    return primary.concat(context);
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

  function bindEvents() {
    dom.sceneSelect.addEventListener("change", () => {
      hideShardBanner();
      loadScene(dom.sceneSelect.value).catch(showError);
    });
    if (dom.storeySelect) dom.storeySelect.addEventListener("change", onFacetChange);
    if (dom.sectionStorey) dom.sectionStorey.addEventListener("change", onSectionChange);
    if (dom.explodeToggle) dom.explodeToggle.addEventListener("change", onExplodeChange);
    dom.contextToggle.addEventListener("change", render);
    dom.dimensionToggle.addEventListener("change", render);
    dom.fitButton.addEventListener("click", fitVisible);
    if (dom.search) {
      dom.search.addEventListener("input", renderObjectList);
      dom.search.addEventListener("keydown", onSearchKey);
    }
    LAYER_IDS.forEach((id) => {
      const box = document.getElementById("layer-" + id);
      if (box) box.addEventListener("change", onLayerChange);
    });
    dom.canvas.addEventListener("pointerdown", pointerDown);
    dom.canvas.addEventListener("pointermove", pointerMove);
    dom.canvas.addEventListener("pointerup", pointerUp);
    dom.canvas.addEventListener("pointercancel", pointerUp);
    dom.canvas.addEventListener("wheel", wheel, { passive: false });
    window.addEventListener("message", onHostCamera);
    window.addEventListener("resize", resizeCanvas);
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(resizeCanvas).observe(dom.canvas.parentElement);
  }

  function onLayerChange() {
    renderObjectList();
    fitVisible();
    updateRuntime();
    updateQuery(state.sceneEntry && state.sceneEntry.scene_id);
  }

  function onSectionChange() {
    const cut = dom.sectionStorey ? dom.sectionStorey.value : "";
    if (cut && state.wideScope && !state.loadedShards.some((scope) => scope === cut || String(scope).endsWith("+" + cut))) {
      loadWideScope(state.parentScope || "project", { keepFacets: true, storeyHint: cut }).catch(showError);
      return;
    }
    render();
    updateRuntime();
  }

  function onExplodeChange() {
    if (dom.explodeToggle && dom.explodeToggle.checked && state.wideScope) {
      loadAllStoreyShards().catch(showError);
      return;
    }
    fitVisible();
    updateRuntime();
  }

  function onSearchKey(event) {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const match = listedRecords()[0];
    if (!match) return;
    selectObject(match.object.scene_object_id);
    // Search select fits the matched object. Hidden by layer/context toggle → visible set.
    const hitVisible = visibleRecords().some((record) => record.object.scene_object_id === match.object.scene_object_id);
    if (hitVisible) applyFitBounds(Core.visibleBounds([match]));
    else fitVisible();
  }

  function canvasPoint(event) {
    const rect = dom.canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }

  function pointerDown(event) {
    dom.canvas.setPointerCapture(event.pointerId);
    // Box-select marquee: armed by host command/toolbar, or held Alt as a
    // standalone shortcut. Screen-space rect, applied on pointer-up.
    if (state.boxSelect || event.altKey) {
      const point = canvasPoint(event);
      state.marquee = { pointerId: event.pointerId, x0: point[0], y0: point[1], x1: point[0], y1: point[1] };
      render();
      return;
    }
    state.drag = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      moved: false,
      pan: event.shiftKey || event.button === 1
    };
    dom.canvas.classList.add("dragging");
  }

  function pointerMove(event) {
    if (state.marquee && state.marquee.pointerId === event.pointerId) {
      const point = canvasPoint(event);
      state.marquee.x1 = point[0];
      state.marquee.y1 = point[1];
      render();
      return;
    }
    if (!state.drag || state.drag.pointerId !== event.pointerId) return;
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
      state.camera.elevation = clamp(state.camera.elevation + dy * 0.006, -1.35, 1.35);
    }
    render();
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
      render();
      return;
    }
    if (!state.drag || state.drag.pointerId !== event.pointerId) return;
    if (!state.drag.moved) hitSelect(event);
    state.drag = null;
    dom.canvas.classList.remove("dragging");
  }

  function wheel(event) {
    event.preventDefault();
    state.camera.zoom = clamp(state.camera.zoom * Math.exp(-event.deltaY * 0.001), 0.002, 5000);
    render();
  }

  function onHostCamera(event) {
    if (window.parent && event.source !== window.parent) return;
    const data = event.data;
    if (!data || typeof data !== "object" || data.type !== "cdm-shower3d-camera") return;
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
    if (action === "select_box") {
      setBoxSelect(Boolean(data.enabled));
      return;
    }
    if (action === "rotate") {
      state.camera.azimuth -= Number(data.azimuth_delta || 0);
      state.camera.elevation = clamp(
        state.camera.elevation + Number(data.elevation_delta || 0),
        -1.35,
        1.35
      );
      render();
      return;
    }
    if (action === "zoom") {
      const factor = Number(data.factor);
      if (Number.isFinite(factor) && factor > 0) {
        state.camera.zoom = clamp(state.camera.zoom * factor, 0.002, 5000);
        render();
      }
      return;
    }
    if (action === "pan") {
      state.camera.pan[0] += Number(data.dx || 0);
      state.camera.pan[1] += Number(data.dy || 0);
      render();
    }
  }

  function hitSelect(event) {
    const rect = dom.canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    for (let index = state.hitRegions.length - 1; index >= 0; index -= 1) {
      const hit = state.hitRegions[index];
      if ((hit.path && ctx.isPointInPath(hit.path, x, y)) || hit.segments.some((segment) => distanceToSegment([x, y], segment[0], segment[1]) <= 6)) {
        selectObject(hit.objectId);
        return;
      }
    }
    selectObject(null);
  }

  function selectObject(id) {
    state.selectedId = id;
    state.multiIds = null;
    renderObjectList();
    renderSelectionCard();
    render();
    if (!id) {
      // The host must learn the canvas cleared, or its pick chip and ui/state
      // snapshot keep the stale object. Older hosts drop the empty id.
      postToParent({ type: "cdm-interactor-pick", scene_object_id: "" });
      return;
    }
    const record = state.records.find((item) => item.object.scene_object_id === id);
    const object = record && record.object;
    const payload = { type: "cdm-interactor-pick", scene_object_id: id };
    if (object && object.solid_id) payload.solid_id = object.solid_id;
    if (object && object.building_object_ids) payload.building_object_ids = object.building_object_ids;
    postToParent(payload);
  }

  function findRecordByAnyId(payload) {
    const sceneId = String(payload.scene_object_id || "");
    const buildingId = String(payload.building_object_id || "");
    if (!sceneId && !buildingId) return null;
    return state.records.find((record) => {
      const object = record.object;
      if (sceneId && object.scene_object_id === sceneId) return true;
      return Boolean(
        buildingId
        && Array.isArray(object.building_object_ids)
        && object.building_object_ids.indexOf(buildingId) >= 0
      );
    }) || null;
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
    applyFitBounds(Core.visibleBounds([record]));
    updateRuntime();
  }

  function setBoxSelect(enabled) {
    state.boxSelect = Boolean(enabled);
    state.marquee = null;
    dom.canvas.style.cursor = state.boxSelect ? "crosshair" : "";
    updateRuntime();
    render();
  }

  function applyMarqueeSelection(box) {
    const xmin = Math.min(box.x0, box.x1);
    const xmax = Math.max(box.x0, box.x1);
    const ymin = Math.min(box.y0, box.y1);
    const ymax = Math.max(box.y0, box.y1);
    const hits = [];
    visibleRecords().forEach((record) => {
      if (record.context) return;
      const points = (record.mesh && record.mesh.points) || [];
      const inside = points.some((point) => {
        const projected = project(displayPoint(point, record.object));
        return projected[0] >= xmin && projected[0] <= xmax && projected[1] >= ymin && projected[1] <= ymax;
      });
      if (inside) hits.push(record.object);
    });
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

  function resizeCanvas() {
    const rect = dom.canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(1, Math.round(rect.width * dpr));
    const height = Math.max(1, Math.round(rect.height * dpr));
    if (dom.canvas.width !== width || dom.canvas.height !== height) {
      dom.canvas.width = width;
      dom.canvas.height = height;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    render();
  }

  function isLayerVisible(object) {
    const box = document.getElementById("layer-" + Core.layerId(object && object.solid_type));
    return !box || box.checked;
  }

  function isDisciplineVisible(object) {
    const boxes = [...dom.disciplineFilters.querySelectorAll("input[type=checkbox]")];
    if (!boxes.length) return true;
    const checked = boxes.filter((box) => box.checked).map((box) => box.value);
    if (!checked.length) return false;
    if (checked.length === boxes.length) return true;
    return checked.includes(object.discipline);
  }

  function sectionAllows(object) {
    const cut = dom.sectionStorey ? dom.sectionStorey.value : "";
    return Core.objectOnStorey(object, cut);
  }

  function distantHides(object) {
    if (state.camera.zoom >= Core.DISTANT_ZOOM) return false;
    const layer = Core.layerId(object && object.solid_type);
    return layer === "slabs" || layer === "openings";
  }

  function visibleRecords() {
    return state.records.filter((record) => {
      if (record.context && !dom.contextToggle.checked) return false;
      if (!isLayerVisible(record.object)) return false;
      if (!isDisciplineVisible(record.object)) return false;
      if (!sectionAllows(record.object)) return false;
      if (distantHides(record.object)) return false;
      return true;
    });
  }

  function applyLodBudget() {
    const objects = state.records.filter((record) => !record.context).length;
    const faces = state.records.reduce((sum, record) => sum + ((record.mesh && record.mesh.faces) || []).length, 0);
    const decision = Core.lodDecision({ objects: objects, faces: faces, zoom: state.camera.zoom });
    state.lod = decision;
    const box = document.getElementById("layer-slabs");
    if (decision.hide_slabs && box) box.checked = false;
    if (decision.banner) showShardBanner(decision.banner);
    else if (state.loadedShards.length) {
      showShardBanner("首屏已载 " + state.loadedShards.join("、"));
    }
  }

  function updateRuntime() {
    const payload = {
      loaded_shards: state.loadedShards.slice(),
      object_count: state.records.filter((record) => !record.context).length,
      face_count: state.records.reduce((sum, record) => sum + ((record.mesh && record.mesh.faces) || []).length, 0),
      lod: state.lod,
      wide_scope: state.wideScope,
      parent_scope: state.parentScope,
      section_storey: dom.sectionStorey ? dom.sectionStorey.value : "",
      explode: Boolean(dom.explodeToggle && dom.explodeToggle.checked),
      focused_id: state.focusedId,
      box_select: state.boxSelect,
      multi_count: state.multiIds ? state.multiIds.size : 0
    };
    window.CDM_IR_3D_RUNTIME = payload;
    return payload;
  }

  function listedRecords() {
    const query = dom.search ? dom.search.value : "";
    return state.records.filter((record) => Core.matchesSearch(record.object, query));
  }

  function applyFitBounds(bounds) {
    if (!bounds) {
      state.camera.target = [0, 0, 0];
      state.camera.zoom = 40;
      state.camera.pan = [0, 0];
      render();
      return;
    }
    state.camera.target = [0, 1, 2].map((axis) => (bounds.min[axis] + bounds.max[axis]) / 2);
    state.camera.pan = [0, 0];
    const corners = boundsCorners(bounds).map(projectUnit);
    const xs = corners.map((point) => point[0]);
    const ys = corners.map((point) => point[1]);
    const spanX = Math.max(...xs) - Math.min(...xs);
    const spanY = Math.max(...ys) - Math.min(...ys);
    const width = dom.canvas.clientWidth || 800;
    const height = dom.canvas.clientHeight || 600;
    state.camera.zoom = 0.78 * Math.min(width / Math.max(spanX, 0.01), height / Math.max(spanY, 0.01));
    render();
  }

  function fitVisible() {
    if (!state.scene) return;
    applyFitBounds(Core.visibleBounds(visibleRecords()));
  }

  function render() {
    const width = dom.canvas.clientWidth || 1;
    const height = dom.canvas.clientHeight || 1;
    ctx.clearRect(0, 0, width, height);
    drawBackground(width, height);
    if (!state.scene) return;
    state.hitRegions = [];
    drawGround(width, height);
    const visible = visibleRecords();
    const faces = [];
    visible.forEach((record) => {
      record.mesh.faces.forEach((face, faceIndex) => {
        const projected = face.map((point) => project(displayPoint(point, record.object)));
        const depth = projected.reduce((sum, point) => sum + point[2], 0) / projected.length;
        faces.push({ record, faceIndex, projected, depth });
      });
    });
    faces.sort((a, b) => a.depth - b.depth);
    faces.forEach(drawFace);
    visible.forEach(drawEdges);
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
    const style = faceStyle(object, item.record.context, item.faceIndex);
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
    visibleRecords().filter((record) => !record.context).forEach((record) => {
      const selected = record.object.scene_object_id === state.selectedId;
      if (!(showAll || selected)) return;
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
    axes.forEach((axis) => {
      const length = Math.max(Math.hypot(axis.vector[0], axis.vector[1]), 0.01);
      const end = [origin[0] + axis.vector[0] / length * 28, origin[1] + axis.vector[1] / length * 28];
      ctx.strokeStyle = axis.color; ctx.fillStyle = axis.color;
      ctx.beginPath(); ctx.moveTo(origin[0], origin[1]); ctx.lineTo(end[0], end[1]); ctx.stroke();
      ctx.fillText(axis.label, end[0] + 4, end[1] + 3);
    });
    ctx.restore();
  }

  function faceStyle(object, context, faceIndex) {
    const visual = Core.visualState(object, context);
    const base = colorFor(object, visual);
    const selected = object.scene_object_id === state.selectedId || isMultiSelected(object);
    let alpha = selected
      ? Math.min(1, Core.disciplineFillAlpha(object, visual, context) + 0.08)
      : Math.max(0.04, Core.disciplineFillAlpha(object, visual, context) - (faceIndex % 3) * 0.03);
    // Focus mode: everything except the focused object fades to a ghost so
    // the highlighted target reads instantly.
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
    if (visual === "outline") return COLORS.outline;
    if (visual === "omitted") return COLORS.omitted;
    if (visual === "context") return COLORS.context;
    return object.discipline === "structure" ? COLORS.solidStructure : COLORS.solidArchitecture;
  }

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
    renderOmissions();
    const shardNote = state.loadedShards.length ? ` · 已载 ${state.loadedShards.length} 片` : "";
    dom.statusLeft.textContent = `${scene.scene_id} · ${String(scene.content_hash || "").slice(0, 12)}${shardNote}`;
    dom.statusRight.textContent = `Viewer ${state.manifest.viewer_version} · Scene ${scene.schema_version} · 本地 Canvas SceneBundle`;
  }

  function renderObjectList() {
    const rows = listedRecords();
    if (!rows.length) {
      dom.objectList.innerHTML = '<p class="empty">场景中没有可展示对象。</p>';
      return;
    }
    dom.objectList.innerHTML = rows.map((record) => {
      const object = record.object;
      const visual = Core.visualState(object, record.context);
      const label = object.display && (object.display.label || object.display.mark) || object.solid_type;
      const renderStatus = Core.objectRenderStatus(object);
      return `<button class="object-row" role="option" data-object-id="${attr(object.scene_object_id)}" aria-selected="${object.scene_object_id === state.selectedId}" style="--dot:${colorFor(object, visual)}">
        <i></i><span><strong>${html(label)}</strong><small>${html(object.solid_type)} · ${record.context ? "上下文" : html(object.discipline)}${renderStatus.drawable ? "" : ` · ${html(renderStatus.label)}`}</small></span>
      </button>`;
    }).join("");
    dom.objectList.querySelectorAll("[data-object-id]").forEach((button) => button.addEventListener("click", () => selectObject(button.dataset.objectId)));
  }

  function renderSelectionCard() {
    const record = state.records.find((item) => item.object.scene_object_id === state.selectedId);
    if (!record) {
      dom.selectionTitle.textContent = "未选择对象";
      dom.selectionSubtitle.textContent = "单击模型或左侧对象列表查看证据。";
      dom.selectionCard.replaceChildren();
      return;
    }
    const object = record.object;
    const label = object.display && (object.display.label || object.display.mark) || object.solid_type;
    dom.selectionTitle.textContent = label;
    dom.selectionSubtitle.textContent = `${object.extractor_id} · ${record.context ? "上下文层" : "选择层"}`;
    const ids = [
      ["Scene Object", object.scene_object_id], ["Solid", object.solid_id],
      ["Candidate", (object.candidate_group_ids || []).join(", ") || "—"],
      ["Building Object", (object.building_object_ids || []).join(", ") || "—"]
    ];
    const status = [
      ["总状态", object.status], ["渲染", object.render_mode], ["几何", object.geometry_status],
      ["竖向", object.z_status], ["身份", object.identity_status],
      ["楼层", (object.storey_refs || []).join(" → ") || "—"],
      ["3D绘制", Core.objectRenderStatus(object).label]
    ];
    const dimensions = (object.dimensions || []).map((dimension) => {
      const drawStatus = Core.dimensionRenderStatus(object, dimension);
      return `<div class="dimension-row ${dimension.status === "unresolved" || !drawStatus.drawable ? "unresolved" : ""}">
        <strong>${html(Core.formatDimension(dimension))}</strong>
        <small>${html(dimension.kind)} · ${html(dimension.status)} · 锚点 ${dimension.anchors.length}</small>
        <small>${html(dimension.derivation)}</small>
        <small>${html(drawStatus.label)}</small>
      </div>`;
    }).join("") || '<p class="empty">没有经过接口发布的尺寸；查看器不会从包围盒猜值。</p>';
    const evidence = (object.evidence_refs || []).map((ref) => `<code>${html(ref)}</code>`).join("") || '<p class="empty">无证据引用</p>';
    const missing = (object.missing_fields || []).map((value) => `<code>${html(value)}</code>`).join("") || '<p class="empty">无缺失字段</p>';
    const display = object.display && Object.keys(object.display).length
      ? `<pre class="muted">${html(JSON.stringify(object.display, null, 2))}</pre>` : '<p class="empty">无附加展示属性</p>';
    dom.selectionCard.innerHTML = `
      ${dataGroup("标识", ids)}
      ${dataGroup("状态", status)}
      <section class="card-group"><h3>完整尺寸</h3>${dimensions}</section>
      <section class="card-group"><h3>证据引用</h3><div class="ref-list">${evidence}</div></section>
      <section class="card-group"><h3>缺失字段</h3><div class="ref-list">${missing}</div></section>
      <section class="card-group"><h3>展示属性</h3>${display}</section>`;
  }

  function renderOmissions() {
    const omissions = state.scene.omissions || [];
    dom.omissionList.innerHTML = omissions.length ? omissions.map((item) => `<div class="omission">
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
  }

  function basis() {
    const az = state.camera.azimuth;
    const el = state.camera.elevation;
    return {
      right: [-Math.sin(az), Math.cos(az), 0],
      up: [-Math.sin(el) * Math.cos(az), -Math.sin(el) * Math.sin(az), Math.cos(el)],
      depth: [Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)]
    };
  }

  function displayPoint(point, object) {
    if (!dom.explodeToggle || !dom.explodeToggle.checked) return point;
    const dz = Core.explodeOffsetZ(object, facets().storeys || [], Core.EXPLODE_GAP_M);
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

  function boundsCorners(bounds) {
    const result = [];
    [bounds.min[0], bounds.max[0]].forEach((x) => [bounds.min[1], bounds.max[1]].forEach((y) => [bounds.min[2], bounds.max[2]].forEach((z) => result.push([x, y, z]))));
    return result;
  }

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

  function drawDataRows(rows) {
    return rows.map(([key, value]) => `<dt>${html(key)}</dt><dd>${html(value)}</dd>`).join("");
  }

  function dataGroup(title, rows) {
    return `<section class="card-group"><h3>${html(title)}</h3><dl class="data-grid">${drawDataRows(rows)}</dl></section>`;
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
    return LAYER_IDS.filter((id) => {
      const box = document.getElementById("layer-" + id);
      return box && box.checked;
    });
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
      if (layers.length && layers.length < LAYER_IDS.length) url.searchParams.set("layers", layers.join(","));
      else url.searchParams.delete("layers");
      history.replaceState(null, "", url);
    } catch (_) {
      /* file:// implementations may disallow history mutation; scene still loads. */
    }
  }

  boot();
})();
