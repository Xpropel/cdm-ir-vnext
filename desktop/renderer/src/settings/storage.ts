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

export const SETTINGS_VERSION = 3;

/** Session timeout bounds, the bridge's TIMEOUT_MIN / TIMEOUT_MAX (cdm_ir/vnext/desktop_bridge/sessions.py). */
export const TIMEOUT_MIN_SECONDS = 15;
export const TIMEOUT_MAX_SECONDS = 900;

export const PREFERRED_PROVIDER = "deepseek-v4-flash";
const QWEN_FALLBACK_ORDER = ["qwen38-max", "qwen-flash", "qwen-plus", "qwen-turbo"];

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
  defaultProvider: PREFERRED_PROVIDER,
  timeoutSeconds: TIMEOUT_MAX_SECONDS,
};

/** v1 saved its defaults (Qwen 3.8 Max, 180 s) with every settings change, so they were never a choice. */
const V1_DEFAULT_TIMEOUT = 180;
/** v2 did the same with Qwen 3.8 Max and 600 s. */
const V2_DEFAULT_TIMEOUT = 600;
/** The default model both v1 and v2 saved. */
const SAVED_DEFAULT_PROVIDER = "qwen38-max";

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
  const v1 = src.v === undefined || src.v === 1;
  const v2 = src.v === 2;
  const providerId = parseProviderId(src.defaultProvider);
  if (providerId && !((v1 || v2) && providerId === SAVED_DEFAULT_PROVIDER)) next.defaultProvider = providerId;
  if (typeof src.timeoutSeconds === "number" && Number.isInteger(src.timeoutSeconds)) {
    const savedDefault =
      (v1 && src.timeoutSeconds === V1_DEFAULT_TIMEOUT) || (v2 && src.timeoutSeconds === V2_DEFAULT_TIMEOUT);
    if (!savedDefault && src.timeoutSeconds >= TIMEOUT_MIN_SECONDS && src.timeoutSeconds <= TIMEOUT_MAX_SECONDS) {
      next.timeoutSeconds = src.timeoutSeconds;
    }
  }
  next.v = SETTINGS_VERSION;
  return next;
}

function isQwenFamily(id: string): boolean {
  const folded = String(id || "").toLowerCase();
  return QWEN_FALLBACK_ORDER.includes(folded) || folded.startsWith("qwen");
}

/** The session model: the current pick, else the saved default, else V4.1 Flash, else a Qwen, else anything available. */
export function pickPreferredProvider(
  items: Array<{ id: string; available?: boolean }>,
  current?: string,
  fallbackDefault?: string,
): string {
  const available = items.filter((item) => item.available !== false);
  const ids = new Set(available.map((item) => item.id));
  if (current && ids.has(current)) return current;
  if (fallbackDefault && ids.has(fallbackDefault)) return fallbackDefault;
  if (ids.has(PREFERRED_PROVIDER)) return PREFERRED_PROVIDER;
  for (const id of QWEN_FALLBACK_ORDER) {
    if (ids.has(id)) return id;
  }
  const otherQwen = available.find((item) => isQwenFamily(item.id));
  if (otherQwen) return otherQwen.id;
  return available[0]?.id ?? current ?? PREFERRED_PROVIDER;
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
