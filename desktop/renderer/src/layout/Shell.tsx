import { useEffect } from "react";
import { DshChatPanel } from "../chat-dsh/DshChatPanel";
import { Canvas2D } from "../display/Canvas2D";
import { FileTreePanel } from "../display/FileTreePanel";
import { InteractorBar } from "../display/InteractorBar";
import { ModeSwitch } from "../display/ModeSwitch";
import { Model3DTab } from "../display/Model3DTab";
import { PlanDocDrawer } from "../display/PlanDocDrawer";
import { SettingsModal } from "../settings/SettingsModal";
import {
  cancelBoxDraft,
  clearActiveFinding,
  closeFocusedDrawer,
  closePane,
  closePlanPreview,
  fillEmptySlot,
  focusDrawer,
  getState,
  setActivePane,
  setSettingsOpen,
  useApp,
} from "../state/store";
import { paneGridLayout } from "../state/viewState";
import { Titlebar } from "./Titlebar";

export function Shell() {
  const { tab, settingsOpen, leftDrawerOpen, rightDrawerOpen, panes, activePaneId, sceneUrl } = useApp();
  const paneLayout = paneGridLayout(panes.length);
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "," && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        setSettingsOpen(true);
        return;
      }
      if (event.key !== "Escape") return;
      if (getState().settingsOpen) return;
      if (cancelBoxDraft()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      if (getState().planPreviewTarget && !getState().planPreviewCollapsed) {
        closePlanPreview();
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      if (clearActiveFinding()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      if (closeFocusedDrawer()) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  return (
    <div className="cdm-shell">
      <Titlebar />
      <div
        className="cdm-shell-body"
        data-left-open={leftDrawerOpen}
        data-right-open={rightDrawerOpen}
        data-pane-count={panes.length}
      >
        <section className="cdm-display-zone">
          <div
            className="cdm-pane-grid"
            data-count={panes.length}
            data-layout={paneLayout}
            data-hidden={tab !== "2d"}
            aria-hidden={tab !== "2d"}
          >
            {panes.map((pane) => (
              <div
                key={pane.id}
                className="cdm-pane"
                data-pane-id={pane.id}
                data-active={pane.id === activePaneId}
                onPointerDown={() => setActivePane(pane.id)}
              >
                {panes.length > 1 ? (
                  <button
                    type="button"
                    className="cdm-pane-close"
                    aria-label="关闭面板"
                    title="关闭面板"
                    onPointerDown={(event) => event.stopPropagation()}
                    onClick={() => closePane(pane.id)}
                  >
                    ×
                  </button>
                ) : null}
                <Canvas2D paneId={pane.id} />
              </div>
            ))}
            {panes.length === 3 ? (
              <button
                type="button"
                className="cdm-pane cdm-pane-slot"
                aria-label="空槽占位，点击添加面板"
                onClick={() => fillEmptySlot()}
              >
                <span className="cdm-canvas-empty cdm-overlay">尚未选图</span>
              </button>
            ) : null}
          </div>
          {tab === "3d" || sceneUrl ? (
            // Keep the scene iframe mounted while 2D is on screen so the 3D
            // camera/selection state survives model-driven 2D↔3D content switches.
            <div
              className="cdm-scene-zone"
              data-hidden={tab !== "3d"}
              aria-hidden={tab !== "3d"}
            >
              <Model3DTab />
            </div>
          ) : null}
          <div className="cdm-display-chrome">
            <ModeSwitch />
          </div>
          <InteractorBar />
        </section>
        <aside
          id="cdm-drawer-left"
          className="cdm-drawer cdm-drawer-left cdm-glass"
          data-open={leftDrawerOpen}
          aria-hidden={!leftDrawerOpen}
          aria-label="文件列表"
          onMouseDown={() => focusDrawer("left")}
        >
          <FileTreePanel />
        </aside>
        <PlanDocDrawer />
        <aside
          id="cdm-drawer-right"
          className="cdm-drawer cdm-drawer-right cdm-glass"
          data-open={rightDrawerOpen}
          aria-hidden={!rightDrawerOpen}
          aria-label="对话"
          onMouseDown={() => focusDrawer("right")}
        >
          <DshChatPanel />
        </aside>
      </div>
      {settingsOpen ? <SettingsModal /> : null}
    </div>
  );
}
