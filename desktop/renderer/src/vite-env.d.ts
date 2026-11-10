/// <reference types="vite/client" />

export type CdmTheme = "dark" | "light";
export type CdmPlatform = "darwin" | "win32" | "linux";

export type CdmDesktop = {
  bridgeOrigin: string;
  dshOrigin: string;
  platform: CdmPlatform;
  theme: CdmTheme;
  setTheme: (theme: CdmTheme) => void;
};

declare global {
  interface Window {
    cdmDesktop?: CdmDesktop;
  }
}

interface ImportMetaEnv {
  readonly VITE_BRIDGE_ORIGIN?: string;
  readonly VITE_CLIENT_LOG?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

export {};
