export type ThemeName = "dark" | "light";

export type FontFamilyId =
  | "system"
  | "PingFang SC"
  | "Hiragino Sans GB"
  | "Noto Sans SC"
  | "Songti SC"
  | "Inter";

export type FontSizeBase = 12 | 13 | 14 | 16;

export type SettingsProvider = string;

export const SETTINGS_VERSION = 2;

export type CdmSettings = {
  v: typeof SETTINGS_VERSION;
  theme: ThemeName;
  fontFamily: FontFamilyId;
  fontSizeBase: FontSizeBase;
  defaultProvider: SettingsProvider;
  timeoutSeconds: number;
};

export const SETTINGS_KEY = "cdm-settings";
export const THEME_KEY = "cdm-theme";

export const SYSTEM_FONT_STACK =
  '"SF Pro Display", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", sans-serif';

export const FONT_FAMILY_OPTIONS: { id: FontFamilyId; label: string; stack: string }[] = [
  { id: "system", label: "系统默认", stack: SYSTEM_FONT_STACK },
  { id: "PingFang SC", label: "苹方", stack: '"PingFang SC", "Hiragino Sans GB", "Noto Sans SC", sans-serif' },
  { id: "Hiragino Sans GB", label: "冬青黑体", stack: '"Hiragino Sans GB", "PingFang SC", "Noto Sans SC", sans-serif' },
  { id: "Noto Sans SC", label: "思源黑体", stack: '"Noto Sans SC", "PingFang SC", sans-serif' },
  { id: "Songti SC", label: "宋体", stack: '"Songti SC", "Noto Serif SC", serif' },
  { id: "Inter", label: "Inter", stack: 'Inter, "SF Pro Display", "PingFang SC", sans-serif' },
];

export const FONT_SIZE_OPTIONS: { px: FontSizeBase; label: string }[] = [
  { px: 12, label: "小" },
  { px: 13, label: "默认" },
  { px: 14, label: "中" },
  { px: 16, label: "大" },
];

export const DEFAULT_SETTINGS: CdmSettings = {
  v: SETTINGS_VERSION,
  theme: "dark",
  fontFamily: "system",
  fontSizeBase: 13,
  defaultProvider: "qwen38-max",
  timeoutSeconds: 600,
};

/** v1 saved its 180 s default with every settings change, so a v1 180 was never a choice. */
const V1_DEFAULT_TIMEOUT = 180;

const FONT_IDS = new Set<string>(FONT_FAMILY_OPTIONS.map((item) => item.id));
const FONT_SIZES = new Set<number>(FONT_SIZE_OPTIONS.map((item) => item.px));
const THEMES = new Set<string>(["dark", "light"]);
const PROVIDER_ID_RE = /^[a-z][a-z0-9-]{1,31}$/;

export function parseProviderId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const folded = value.trim().toLowerCase().replace(/_/g, "-");
  if (folded === "live") return "cursor-cli";
  if (PROVIDER_ID_RE.test(folded)) return folded;
  return null;
}

export function fontStack(id: FontFamilyId): string {
  return FONT_FAMILY_OPTIONS.find((item) => item.id === id)?.stack ?? SYSTEM_FONT_STACK;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function parseSettings(raw: unknown): CdmSettings {
  const src = asRecord(raw);
  const next: CdmSettings = { ...DEFAULT_SETTINGS };
  if (src.theme === "dark" || src.theme === "light" || THEMES.has(String(src.theme))) {
    if (src.theme === "dark" || src.theme === "light") next.theme = src.theme;
  }
  if (typeof src.fontFamily === "string" && FONT_IDS.has(src.fontFamily)) {
    next.fontFamily = src.fontFamily as FontFamilyId;
  }
  if (typeof src.fontSizeBase === "number" && FONT_SIZES.has(src.fontSizeBase)) {
    next.fontSizeBase = src.fontSizeBase as FontSizeBase;
  }
  const providerId = parseProviderId(src.defaultProvider);
  if (providerId) next.defaultProvider = providerId;
  if (typeof src.timeoutSeconds === "number" && Number.isInteger(src.timeoutSeconds)) {
    const v1Default = src.v !== SETTINGS_VERSION && src.timeoutSeconds === V1_DEFAULT_TIMEOUT;
    if (!v1Default && src.timeoutSeconds >= 15 && src.timeoutSeconds <= 600) next.timeoutSeconds = src.timeoutSeconds;
  }
  next.v = SETTINGS_VERSION;
  return next;
}

export function loadSettings(): CdmSettings {
  let parsed: unknown = null;
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) parsed = JSON.parse(raw);
  } catch {
    parsed = null;
  }
  const settings = parseSettings(parsed);
  if (parsed === null) {
    const theme = localStorage.getItem(THEME_KEY);
    if (theme === "dark" || theme === "light") settings.theme = theme;
  }
  return settings;
}

export function saveSettings(settings: CdmSettings): void {
  const payload: CdmSettings = { ...settings, v: SETTINGS_VERSION };
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(payload));
  localStorage.setItem(THEME_KEY, payload.theme);
}

export function applySettingsToDocument(settings: CdmSettings): void {
  const root = document.documentElement;
  root.dataset.theme = settings.theme;
  root.style.setProperty("--cdm-font-family", fontStack(settings.fontFamily));
  root.style.setProperty("--cdm-font-size-base", `${settings.fontSizeBase}px`);
}

export function exportSettingsJson(settings: CdmSettings): void {
  const payload = {
    v: SETTINGS_VERSION,
    theme: settings.theme,
    fontFamily: settings.fontFamily,
    fontSizeBase: settings.fontSizeBase,
    defaultProvider: settings.defaultProvider,
    timeoutSeconds: settings.timeoutSeconds,
  };
  const blob = new Blob([`${JSON.stringify(payload, null, 2)}\n`], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "cdm-settings.json";
  link.click();
  URL.revokeObjectURL(url);
}
