import { applyTheme, setDisplayLayout, setSettingsOpen, toggleDrawer, useApp } from "../state/store";
import { layoutPresetFromCount } from "../state/viewState";

function SunIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="3" />
      <path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8M3.2 3.2l1.3 1.3M11.5 11.5l1.3 1.3M3.2 12.8l1.3-1.3M11.5 4.5l1.3-1.3" />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M12.6 10.2A5.2 5.2 0 1 1 5.8 3.4 4.1 4.1 0 1 0 12.6 10.2z" />
    </svg>
  );
}

function MenuIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <path d="M3 5h10" />
      <path d="M3 8h10" />
      <path d="M3 11h10" />
    </svg>
  );
}

function SidebarLeftIcon() {
  return (
    <svg className="cdm-sidebar-toggle" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect x="2.25" y="3.25" width="11.5" height="9.5" rx="2" />
      <path d="M5.5 3.25v9.5" />
    </svg>
  );
}

function LayoutOneIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect x="3" y="3" width="10" height="10" rx="1.2" />
    </svg>
  );
}

function LayoutTwoIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect x="2.5" y="3" width="5" height="10" rx="1" />
      <rect x="8.5" y="3" width="5" height="10" rx="1" />
    </svg>
  );
}

function LayoutFourIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect x="2.5" y="2.5" width="5" height="5" rx="0.8" />
      <rect x="8.5" y="2.5" width="5" height="5" rx="0.8" />
      <rect x="2.5" y="8.5" width="5" height="5" rx="0.8" />
      <rect x="8.5" y="8.5" width="5" height="5" rx="0.8" />
    </svg>
  );
}

function SidebarRightIcon() {
  return (
    <svg className="cdm-sidebar-toggle" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect x="2.25" y="3.25" width="11.5" height="9.5" rx="2" />
      <path d="M10.5 3.25v9.5" />
    </svg>
  );
}

export function Titlebar() {
  const { theme, leftDrawerOpen, rightDrawerOpen, panes } = useApp();
  const platform = window.cdmDesktop?.platform ?? "darwin";
  const layout = layoutPresetFromCount(panes.length);
  return (
    <header className={`cdm-titlebar${platform === "darwin" ? "" : " cdm-titlebar-win"}`}>
      <div className="cdm-titlebar-actions cdm-titlebar-actions-left">
        <button
          type="button"
          className="cdm-icon-btn cdm-sidebar-btn"
          aria-label={leftDrawerOpen ? "关闭文件列表" : "打开文件列表"}
          aria-expanded={leftDrawerOpen}
          aria-controls="cdm-drawer-left"
          data-active={leftDrawerOpen}
          onClick={() => toggleDrawer("left")}
        >
          <SidebarLeftIcon />
        </button>
        <button
          type="button"
          className="cdm-icon-btn cdm-layout-btn"
          data-layout="1"
          data-active={layout === 1}
          aria-label="单屏"
          title="单屏"
          onClick={() => setDisplayLayout(1)}
        >
          <LayoutOneIcon />
        </button>
        <button
          type="button"
          className="cdm-icon-btn cdm-layout-btn"
          data-layout="2"
          data-active={layout === 2}
          aria-label="左右分屏"
          title="左右分屏"
          onClick={() => setDisplayLayout(2)}
        >
          <LayoutTwoIcon />
        </button>
        <button
          type="button"
          className="cdm-icon-btn cdm-layout-btn"
          data-layout="4"
          data-active={layout === 4}
          aria-label="四宫格"
          title="四宫格"
          onClick={() => setDisplayLayout(4)}
        >
          <LayoutFourIcon />
        </button>
      </div>
      <div className="cdm-titlebar-title">CAD Harness</div>
      <div className="cdm-titlebar-spacer" />
      <div className="cdm-titlebar-actions">
        <button
          type="button"
          className="cdm-icon-btn"
          aria-label={theme === "dark" ? "切换浅色" : "切换深色"}
          onClick={() => applyTheme(theme === "dark" ? "light" : "dark")}
        >
          {theme === "dark" ? <SunIcon /> : <MoonIcon />}
        </button>
        <button
          type="button"
          className="cdm-icon-btn cdm-menu-btn"
          aria-label="设置"
          onClick={() => setSettingsOpen(true)}
        >
          <MenuIcon />
        </button>
        <button
          type="button"
          className="cdm-icon-btn cdm-sidebar-btn"
          aria-label={rightDrawerOpen ? "关闭对话" : "打开对话"}
          aria-expanded={rightDrawerOpen}
          aria-controls="cdm-drawer-right"
          data-active={rightDrawerOpen}
          onClick={() => toggleDrawer("right")}
        >
          <SidebarRightIcon />
        </button>
      </div>
    </header>
  );
}
