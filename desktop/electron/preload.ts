import { contextBridge, ipcRenderer } from "electron";

function readArg(name: string, fallback: string): string {
  const prefix = `--${name}=`;
  const hit = process.argv.find((item) => item.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : fallback;
}

const platform = process.platform === "darwin" || process.platform === "win32" || process.platform === "linux"
  ? process.platform
  : "darwin";

const themeArg = readArg("cdm-theme", "dark");
const theme = themeArg === "light" ? "light" : "dark";

contextBridge.exposeInMainWorld("cdmDesktop", {
  bridgeOrigin: readArg("cdm-bridge-origin", "http://127.0.0.1:18765"),
  dshOrigin: readArg("cdm-dsh-origin", "http://127.0.0.1:13080"),
  platform,
  theme,
  setTheme(next: "dark" | "light"): void {
    if (next !== "dark" && next !== "light") return;
    ipcRenderer.send("cdm:set-theme", next);
  },
});
