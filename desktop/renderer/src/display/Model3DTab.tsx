import { useEffect, useRef } from "react";
import { classifyScenePickMessage } from "./scenePickMessage";
import {
  SCENE_FINDING_TYPE,
  SCENE_SOURCE_TYPE,
  classifySceneFindingMessage,
  classifySceneSourceMessage,
  sceneFindingsMessage,
} from "./sceneSourceMessage";
import { SCENE_SCREENSHOT_TYPE, classifySceneScreenshotMessage, storeyHintCommand } from "./sceneStageMessage";
import {
  applyScenePick,
  clearScenePick,
  clearSceneFocus,
  focusSceneObject,
  getState,
  loadFindingIndex,
  openSceneSource,
  revealStoredFinding,
  SCENE_CAMERA_EVENT,
  setSceneBoxSelect,
  showBuildingModel,
  useApp,
  type SceneCameraCommand,
} from "../state/store";

const REASON_LABELS: Record<string, string> = {
  missing_shower3d_package: "工程目录下没有 3D_Shower 包（也不会去猜 matplotlib PNG）",
  missing_building_model: "没有 building-model 对象文件",
  missing_l7_geometry: "没有 L7 参数几何",
};

const PICK_TYPE = "cdm-interactor-pick";
const READY_TYPE = "cdm-shower3d-ready";
const CAMERA_TYPE = "cdm-shower3d-camera";
const ROTATE_STEP = 0.18;
const PAN_STEP = 28;
const ZOOM_IN = 1.18;
const ZOOM_OUT = 1 / 1.18;

type CameraAction =
  | { type: typeof CAMERA_TYPE; action: "reset" }
  | { type: typeof CAMERA_TYPE; action: "rotate"; azimuth_delta?: number; elevation_delta?: number }
  | { type: typeof CAMERA_TYPE; action: "zoom"; factor: number }
  | { type: typeof CAMERA_TYPE; action: "pan"; dx?: number; dy?: number }
  | { type: typeof CAMERA_TYPE; action: "focus"; building_object_id?: string; scene_object_id?: string }
  | { type: typeof CAMERA_TYPE; action: "select_box"; enabled: boolean }
  | { type: typeof CAMERA_TYPE; action: "storey"; storey?: string; drawing_id?: string; top?: boolean }
  | { type: typeof CAMERA_TYPE; action: "tour" }
  | { type: typeof CAMERA_TYPE; action: "grow" }
  | { type: typeof CAMERA_TYPE; action: "screenshot"; width?: number };

/** The viewer's screenshot: a sandboxed frame may not download, the host saves it. */
function savePng(name: string, dataUrl: string): void {
  const link = document.createElement("a");
  link.href = dataUrl;
  link.download = name;
  link.click();
}

function allowedFrameOrigin(origin: string): boolean {
  if (origin === "null") return true;
  try {
    const url = new URL(origin);
    return url.hostname === "127.0.0.1" || url.hostname === "localhost";
  } catch {
    return false;
  }
}

export function Model3DTab() {
  const {
    readiness,
    projectId,
    interactionMode,
    sceneUrl,
    sceneScope,
    activeObject,
    sceneBoxSelect,
    sceneSourceNote,
    findingIndex,
    findingOverlayVisible,
    tab,
    drawingId,
    buildingMode,
  } = useApp();
  const frameRef = useRef<HTMLIFrameElement | null>(null);
  const hostRef = useRef<HTMLDivElement | null>(null);
  /** The viewer has loaded its scene and listens. */
  const viewerReadyRef = useRef(false);
  /** The sheet the viewer was last pointed at. */
  const storeyHintRef = useRef("");

  function postCamera(payload: CameraAction): void {
    frameRef.current?.contentWindow?.postMessage(payload, "*");
  }

  function postSceneCommand(command: SceneCameraCommand): void {
    postCamera({ type: CAMERA_TYPE, ...command });
  }

  /** Opening the 3D view from a floor plan goes straight to that storey. */
  function postStoreyHint(): void {
    if (!viewerReadyRef.current) return;
    const snapshot = getState();
    const command = storeyHintCommand({
      visible: snapshot.tab === "3d",
      buildingMode: snapshot.buildingMode,
      drawingId: snapshot.drawingId,
      lastDrawingId: storeyHintRef.current,
    });
    if (!command) return;
    storeyHintRef.current = command.drawing_id;
    postCamera({ type: CAMERA_TYPE, ...command });
  }

  /** The project's review findings, for the viewer to pin on the components they cite. */
  function postFindings(): void {
    const snapshot = getState();
    const marks = snapshot.findingOverlayVisible
      ? snapshot.findingIndex.groups.flatMap((group) => group.marks)
      : [];
    frameRef.current?.contentWindow?.postMessage(sceneFindingsMessage(marks), "*");
  }

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      if (event.source !== frameRef.current?.contentWindow) return;
      if (!allowedFrameOrigin(String(event.origin || ""))) return;
      const data = event.data;
      if (!data || typeof data !== "object") return;
      const type = (data as { type?: unknown }).type;
      if (type === READY_TYPE) {
        // The iframe (re)loaded: replay the persisted focus target and the
        // marquee toggle so a scene reload does not silently drop them.
        const snapshot = getState();
        if (snapshot.sceneFocus) {
          postCamera({ type: CAMERA_TYPE, action: "focus", building_object_id: snapshot.sceneFocus });
        }
        if (snapshot.sceneBoxSelect) {
          postCamera({ type: CAMERA_TYPE, action: "select_box", enabled: true });
        }
        // The findings list is fetched when something first needs it; the
        // effect below posts it once it arrives.
        if (snapshot.findingIndex.status === "idle") void loadFindingIndex();
        else postFindings();
        // A reloaded viewer starts on the whole building again.
        viewerReadyRef.current = true;
        storeyHintRef.current = "";
        postStoreyHint();
        return;
      }
      if (type === SCENE_SCREENSHOT_TYPE) {
        const shot = classifySceneScreenshotMessage(data);
        if (shot.kind === "save") savePng(shot.name, shot.data_url);
        return;
      }
      if (type === SCENE_FINDING_TYPE) {
        const finding = classifySceneFindingMessage(data);
        if (finding.kind === "open") void revealStoredFinding(finding.finding_id, finding.drawing_id);
        return;
      }
      if (type === SCENE_SOURCE_TYPE) {
        // The component card's "在图纸中查看": open the source sheet in 2D and
        // highlight the entities the component was read from.
        const source = classifySceneSourceMessage(data);
        if (source.kind === "open") void openSceneSource(source.payload);
        return;
      }
      if (type !== PICK_TYPE) return;
      const message = classifyScenePickMessage(data);
      if (message.kind === "clear") {
        clearScenePick();
        return;
      }
      if (message.kind === "pick") applyScenePick(message.payload);
    }
    window.addEventListener("message", onMessage);
    function onSceneCamera(event: Event) {
      const detail = (event as CustomEvent<SceneCameraCommand>).detail;
      if (!detail || typeof detail !== "object") return;
      postSceneCommand(detail);
    }
    window.addEventListener(SCENE_CAMERA_EVENT, onSceneCamera);
    return () => {
      window.removeEventListener("message", onMessage);
      window.removeEventListener(SCENE_CAMERA_EVENT, onSceneCamera);
    };
  }, []);

  useEffect(() => {
    if (sceneUrl) postFindings();
  }, [findingIndex, findingOverlayVisible, sceneUrl]);

  useEffect(() => {
    // another scene loads into the frame: wait for its ready message
    viewerReadyRef.current = false;
  }, [sceneUrl]);

  useEffect(() => {
    postStoreyHint();
  }, [tab, drawingId, buildingMode]);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (!sceneUrl) return;
      // The scene host stays mounted (hidden) in the 2D view to preserve the
      // iframe; keyboard camera control must only bind while 3D is visible.
      if (getState().tab !== "3d") return;
      const host = hostRef.current;
      if (!host) return;
      const target = event.target;
      if (target instanceof HTMLElement) {
        const tag = target.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable) {
          return;
        }
      }
      if (!host.contains(document.activeElement) && document.activeElement !== document.body) {
        return;
      }
      const key = event.key;
      if (key === "Home" || key === "0" || key === "r" || key === "R") {
        event.preventDefault();
        postCamera({ type: CAMERA_TYPE, action: "reset" });
        return;
      }
      if (key === "+" || key === "=") {
        event.preventDefault();
        postCamera({ type: CAMERA_TYPE, action: "zoom", factor: ZOOM_IN });
        return;
      }
      if (key === "-" || key === "_") {
        event.preventDefault();
        postCamera({ type: CAMERA_TYPE, action: "zoom", factor: ZOOM_OUT });
        return;
      }
      if (key === "ArrowLeft" || key === "ArrowRight" || key === "ArrowUp" || key === "ArrowDown") {
        event.preventDefault();
        if (event.shiftKey) {
          const dx = key === "ArrowLeft" ? -PAN_STEP : key === "ArrowRight" ? PAN_STEP : 0;
          const dy = key === "ArrowUp" ? -PAN_STEP : key === "ArrowDown" ? PAN_STEP : 0;
          postCamera({ type: CAMERA_TYPE, action: "pan", dx, dy });
          return;
        }
        const azimuth = key === "ArrowLeft" ? -ROTATE_STEP : key === "ArrowRight" ? ROTATE_STEP : 0;
        const elevation = key === "ArrowUp" ? ROTATE_STEP : key === "ArrowDown" ? -ROTATE_STEP : 0;
        postCamera({
          type: CAMERA_TYPE,
          action: "rotate",
          azimuth_delta: azimuth,
          elevation_delta: elevation,
        });
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sceneUrl]);

  if (sceneUrl) {
    return (
      <div className="cdm-scene-host" ref={hostRef} tabIndex={0}>
        <div className="cdm-scene-toolbar" role="toolbar" aria-label="3D 相机">
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "rotate", azimuth_delta: -ROTATE_STEP })}>
            左转
          </button>
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "rotate", azimuth_delta: ROTATE_STEP })}>
            右转
          </button>
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "rotate", elevation_delta: ROTATE_STEP })}>
            仰视
          </button>
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "rotate", elevation_delta: -ROTATE_STEP })}>
            俯视
          </button>
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "zoom", factor: ZOOM_IN })}>
            放大
          </button>
          <button type="button" onClick={() => postCamera({ type: CAMERA_TYPE, action: "zoom", factor: ZOOM_OUT })}>
            缩小
          </button>
          <button
            type="button"
            disabled={!(activeObject?.building_object_ids || []).length && !activeObject?.scene_object_id}
            title="相机对准当前选中对象并高亮"
            onClick={() => {
              const buildingId = (activeObject?.building_object_ids || [])[0];
              if (buildingId) {
                focusSceneObject(buildingId);
              } else if (activeObject?.scene_object_id) {
                postCamera({
                  type: CAMERA_TYPE,
                  action: "focus",
                  scene_object_id: activeObject.scene_object_id,
                });
              }
            }}
          >
            聚焦所选
          </button>
          <button
            type="button"
            data-active={sceneBoxSelect}
            aria-pressed={sceneBoxSelect}
            title="屏幕矩形框选可见对象（也可按住 Alt 拖拽）"
            onClick={() => setSceneBoxSelect(!sceneBoxSelect)}
          >
            框选
          </button>
          <button
            type="button"
            title="恢复全景并清除聚焦"
            onClick={() => {
              clearSceneFocus();
              postCamera({ type: CAMERA_TYPE, action: "reset" });
            }}
          >
            复位
          </button>
          {sceneSourceNote && !sceneSourceNote.drawingId ? (
            <span className="cdm-scene-note" role="status">{sceneSourceNote.text}</span>
          ) : null}
        </div>
        <iframe
          ref={frameRef}
          className="cdm-scene-frame"
          title={sceneScope ? `3D 场景 ${sceneScope}` : "3D 场景"}
          src={sceneUrl}
          sandbox="allow-scripts"
        />
      </div>
    );
  }

  return (
    <div className="cdm-placeholder cdm-glass">
      <h2>3D 模型</h2>
      <p className="cdm-note">
        {readiness?.interactive
          ? "已有 3D_Shower Canvas 包，但尚未加载到展示区。"
          : "尚无 3D_Shower Canvas 包，不能假装有可旋转网格。产物不是 matplotlib PNG。"}
      </p>
      {readiness?.interactive ? (
        <p className="cdm-inline">
          <button type="button" onClick={() => showBuildingModel()}>
            打开已发布的 3D 场景
          </button>
        </p>
      ) : null}
      {interactionMode === "interactor" ? (
        <p className="cdm-note">交互器已开。加载场景后单击构件写入 scene_object。</p>
      ) : null}
      {readiness ? (
        <dl>
          <dt>project_id</dt>
          <dd>{projectId}</dd>
          <dt>ready</dt>
          <dd>{String(readiness.ready)}</dd>
          <dt>has_building_model</dt>
          <dd>{String(readiness.has_building_model)}</dd>
          <dt>has_l7_geometry</dt>
          <dd>{String(readiness.has_l7_geometry)}</dd>
          <dt>artifact_kind</dt>
          <dd>{readiness.artifact_kind}</dd>
          <dt>interactive</dt>
          <dd>{String(readiness.interactive)}</dd>
          <dt>reason_codes</dt>
          <dd>
            {readiness.reason_codes.length
              ? (
                <ul className="cdm-note">
                  {readiness.reason_codes.map((code) => (
                    <li key={code}>{REASON_LABELS[code] || code}（{code}）</li>
                  ))}
                </ul>
              )
              : "—"}
          </dd>
          <dt>producer</dt>
          <dd>{readiness.producer}</dd>
        </dl>
      ) : (
        <p className="cdm-note">尚未读到 /readiness/3d。</p>
      )}
      {readiness?.note ? <p className="cdm-note">{readiness.note}</p> : null}
    </div>
  );
}
