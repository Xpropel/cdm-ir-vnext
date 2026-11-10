import { setInteractionTool, useApp, viewActiveObjectIn3D } from "../state/store";
import { formatPickPayload } from "./pickPayload";

function PickIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3.5 2.5 7 13l1.4-3.1L12.5 13 13 12.4 9.2 9.2 12.4 7.8z" />
    </svg>
  );
}

function BoxIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <rect x="3.2" y="3.2" width="9.6" height="9.6" rx="1" strokeDasharray="2 1.6" />
    </svg>
  );
}

function CubeIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 1.8 14 5v6L8 14.2 2 11V5z" />
      <path d="M2 5l6 3.2L14 5M8 8.2v6" />
    </svg>
  );
}

export function InteractorBar() {
  const { tab, interactionMode, interactionTool, activeObject } = useApp();
  if (tab !== "2d" || interactionMode !== "interactor") return null;
  const canView3D = Boolean((activeObject?.building_object_ids || []).length);
  const pickPayload = formatPickPayload(activeObject);
  return (
    <div className="cdm-interactor-bar cdm-glass" role="toolbar" aria-label="交互工具">
      <button
        type="button"
        className="cdm-interactor-bar-btn"
        data-tool="pick"
        data-active={interactionTool === "pick"}
        aria-label="鼠标点选"
        title="鼠标点选"
        onClick={() => setInteractionTool("pick")}
      >
        <PickIcon />
        <span>点选</span>
      </button>
      <button
        type="button"
        className="cdm-interactor-bar-btn"
        data-tool="box"
        data-active={interactionTool === "box"}
        aria-label="区域框选"
        title="区域框选"
        onClick={() => setInteractionTool("box")}
      >
        <BoxIcon />
        <span>框选</span>
      </button>
      {canView3D ? (
        <button
          type="button"
          className="cdm-interactor-bar-btn"
          data-tool="view3d"
          aria-label="在 3D 中查看选中对象"
          title="切到 3D 场景并聚焦当前选中对象"
          onClick={() => viewActiveObjectIn3D()}
        >
          <CubeIcon />
          <span>在 3D 中查看</span>
        </button>
      ) : null}
      <span className="cdm-pick-chip" data-empty={activeObject ? undefined : "true"} title={pickPayload}>
        {pickPayload}
      </span>
    </div>
  );
}
