import { setInteractionMode, showBuildingModel, useApp } from "../state/store";

export function ModeSwitch() {
  const { tab, interactionMode, buildingMode } = useApp();
  const buildingOn = tab === "3d" && buildingMode;
  const showerOn = !buildingOn && interactionMode === "shower";
  const interactorOn = !buildingOn && interactionMode === "interactor";
  return (
    <div className="cdm-mode-switch cdm-glass" role="group" aria-label="展示模式">
      <button
        type="button"
        className="cdm-mode-switch-btn"
        data-mode="shower"
        data-active={showerOn}
        aria-pressed={showerOn}
        aria-label="展示器 Shower"
        onClick={() => setInteractionMode("shower")}
      >
        展示器
      </button>
      <button
        type="button"
        className="cdm-mode-switch-btn"
        data-mode="interactor"
        data-active={interactorOn}
        aria-pressed={interactorOn}
        aria-label="交互器 Interactor"
        onClick={() => setInteractionMode("interactor")}
      >
        交互器
      </button>
      <button
        type="button"
        className="cdm-mode-switch-btn"
        data-mode="building"
        data-active={buildingOn}
        aria-pressed={buildingOn}
        aria-label="主体模型"
        title="整栋建筑+结构轻量模型"
        onClick={() => showBuildingModel()}
      >
        主体模型
      </button>
    </div>
  );
}
