import { useEffect, useRef, useState, type ReactElement } from "react";
import {
  availableProviders,
  deleteSettingsProvider,
  getProvidersHealth,
  listCredentialSlots,
  listProviders,
  listSettingsProviders,
  notifyProvidersChanged,
  PROVIDERS_CHANGED_EVENT,
  saveCredentialSlot,
  saveSettingsProvider,
  type CredentialSlot,
  type CustomProviderRecord,
  type ProviderCatalogItem,
} from "../api/bridge";
import {
  applyAvailableProviders,
  EMPTY_PROVIDERS_HINT,
  resetSettings,
  setModelReasoningEffort,
  setSettingsOpen,
  updateSettings,
  useApp,
} from "../state/store";
import {
  FONT_FAMILY_OPTIONS,
  FONT_SIZE_OPTIONS,
  formatEffortLabel,
  exportSettingsJson,
  loadSettings,
  parseSettings,
  TIMEOUT_MAX_SECONDS,
  TIMEOUT_MIN_SECONDS,
  type FontFamilyId,
  type FontSizeBase,
  type ReasoningEffortSetting,
} from "./storage";

type SectionId = "appearance" | "model" | "about";

function PaletteIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="5.5" />
      <circle cx="6" cy="6.2" r="1" />
      <circle cx="9.4" cy="5.8" r="1" />
      <circle cx="10.2" cy="8.6" r="1" />
    </svg>
  );
}

function CpuIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.2" />
      <path d="M8 2.4v1.8M8 11.8v1.8M2.4 8h1.8M11.8 8h1.8" />
    </svg>
  );
}

function InfoIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 7.2v4M8 5.2v.2" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M4.2 4.2 11.8 11.8M11.8 4.2 4.2 11.8" />
    </svg>
  );
}

const SECTIONS: { id: SectionId; label: string; icon: () => ReactElement }[] = [
  { id: "appearance", label: "外观", icon: PaletteIcon },
  { id: "model", label: "模型", icon: CpuIcon },
  { id: "about", label: "关于", icon: InfoIcon },
];

const EMPTY_CUSTOM = {
  id: "",
  display_name: "",
  base_url: "",
  model: "",
  timeout_seconds: 180,
  api_key: "",
};

function probeLabel(flag: boolean | undefined): string {
  if (flag === true) return "已安装";
  if (flag === false) return "未检测到";
  return "未知";
}

function slotNote(slot: CredentialSlot | undefined): string {
  if (!slot?.present) return "未保存";
  return slot.fingerprint ? `已保存 ****${slot.fingerprint}` : "已保存";
}

export function SettingsModal() {
  const {
    theme,
    fontFamily,
    fontSizeBase,
    timeoutSeconds,
    provider,
    reasoningEffort,
    preferredReasoningEffort,
    reasoningEffortByProvider,
    defaultProvider,
    providers,
    health,
  } = useApp();
  const [section, setSection] = useState<SectionId>("appearance");
  const [catalog, setCatalog] = useState<ProviderCatalogItem[]>([]);
  const [customRows, setCustomRows] = useState<CustomProviderRecord[]>([]);
  const [slots, setSlots] = useState<CredentialSlot[]>([]);
  const [deepseekKey, setDeepseekKey] = useState("");
  const [customForm, setCustomForm] = useState(EMPTY_CUSTOM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [probing, setProbing] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const refreshLists = (): void => {
    void listProviders()
      .then((result) => {
        const rows = availableProviders(result.providers ?? []);
        setCatalog(rows);
        applyAvailableProviders(rows);
      })
      .catch(() => undefined);
    void listSettingsProviders()
      .then((result) => setCustomRows(result.providers ?? []))
      .catch(() => undefined);
    void listCredentialSlots()
      .then((result) => setSlots(result.slots ?? []))
      .catch(() => undefined);
  };

  useEffect(() => {
    refreshLists();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, refreshLists);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, refreshLists);
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setSettingsOpen(false);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const sizeIndex = Math.max(
    0,
    FONT_SIZE_OPTIONS.findIndex((item) => item.px === fontSizeBase),
  );
  const deepseekSlot = slots.find((item) => item.id === "deepseek");
  const modelOptions = availableProviders(catalog);
  const selectedDefaultItem = modelOptions.find((item) => item.id === defaultProvider) ?? null;
  const selectedDefault = selectedDefaultItem ? selectedDefaultItem.id : "";
  const defaultEfforts = selectedDefaultItem?.reasoning_efforts ?? [];
  const currentDefaultEffort =
    (selectedDefault && reasoningEffortByProvider[selectedDefault]) ||
    selectedDefaultItem?.default_reasoning_effort ||
    preferredReasoningEffort;
  const builtinRows = modelOptions.filter((item) => item.kind !== "openai_compat");

  const refreshHealth = async (): Promise<void> => {
    setProbing(true);
    setStatus("正在检测模型…");
    try {
      await getProvidersHealth(true);
      notifyProvidersChanged();
      refreshLists();
      setStatus("探活完成");
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "探活失败");
    } finally {
      setProbing(false);
    }
  };

  const saveDeepseek = async (): Promise<void> => {
    const key = deepseekKey.trim();
    if (!key) {
      setStatus("请输入 DeepSeek API Key");
      return;
    }
    try {
      const result = await saveCredentialSlot("deepseek", key);
      setDeepseekKey("");
      setStatus(`DeepSeek 密钥已保存 ****${result.fingerprint}`);
      notifyProvidersChanged();
      refreshLists();
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "保存失败");
    }
  };

  const saveCustom = async (): Promise<void> => {
    const id = customForm.id.trim().toLowerCase();
    if (!id || !customForm.base_url.trim()) {
      setStatus("自定义端点需要 id 与 base_url");
      return;
    }
    try {
      const body: Parameters<typeof saveSettingsProvider>[0] = {
        id,
        display_name: customForm.display_name.trim() || id,
        base_url: customForm.base_url.trim(),
        model: customForm.model.trim() || id,
        timeout_seconds: customForm.timeout_seconds,
        kind: "openai_compat",
      };
      if (customForm.api_key.trim()) body.api_key = customForm.api_key.trim();
      await saveSettingsProvider(body);
      setCustomForm(EMPTY_CUSTOM);
      setEditingId(null);
      setStatus(`已保存自定义端点 ${id}`);
      notifyProvidersChanged();
      refreshLists();
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "保存失败");
    }
  };

  const removeCustom = async (id: string): Promise<void> => {
    try {
      await deleteSettingsProvider(id);
      if (editingId === id) {
        setCustomForm(EMPTY_CUSTOM);
        setEditingId(null);
      }
      setStatus(`已删除 ${id}`);
      notifyProvidersChanged();
      refreshLists();
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "删除失败");
    }
  };

  return (
    <div className="cdm-settings-mask" onMouseDown={() => setSettingsOpen(false)}>
      <div
        className="cdm-settings cdm-glass"
        role="dialog"
        aria-label="设置"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="cdm-settings-title">
          <span>设置</span>
          <button type="button" className="cdm-icon-btn" aria-label="关闭设置" onClick={() => setSettingsOpen(false)}>
            <CloseIcon />
          </button>
        </header>
        <div className="cdm-settings-body">
          <nav className="cdm-settings-nav">
            {SECTIONS.map((item) => (
              <button
                key={item.id}
                type="button"
                className="cdm-settings-nav-btn"
                data-active={section === item.id}
                onClick={() => setSection(item.id)}
              >
                <span className="cdm-settings-nav-icon">
                  <item.icon />
                </span>
                {item.label}
              </button>
            ))}
          </nav>
          <div className="cdm-settings-form">
            {section === "appearance" ? (
              <>
                <label className="cdm-field">
                  <span>主题</span>
                  <div className="cdm-segment">
                    <button
                      type="button"
                      data-active={theme === "dark"}
                      onClick={() => updateSettings({ theme: "dark" })}
                    >
                      深色
                    </button>
                    <button
                      type="button"
                      data-active={theme === "light"}
                      onClick={() => updateSettings({ theme: "light" })}
                    >
                      浅色
                    </button>
                  </div>
                </label>
                <label className="cdm-field">
                  <span>字体</span>
                  <select
                    value={fontFamily}
                    onChange={(event) =>
                      updateSettings({ fontFamily: event.target.value as FontFamilyId })
                    }
                  >
                    {FONT_FAMILY_OPTIONS.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="cdm-field">
                  <span>
                    字号 · {FONT_SIZE_OPTIONS[sizeIndex]?.label} {fontSizeBase}px
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={FONT_SIZE_OPTIONS.length - 1}
                    step={1}
                    value={sizeIndex}
                    onChange={(event) => {
                      const next = FONT_SIZE_OPTIONS[Number(event.target.value)];
                      if (next) updateSettings({ fontSizeBase: next.px as FontSizeBase });
                    }}
                  />
                </label>
              </>
            ) : null}
            {section === "model" ? (
              <>
                <label className="cdm-field">
                  <span>默认模型</span>
                  <div className="cdm-inline">
                    <select
                      value={selectedDefault}
                      title={modelOptions.length ? undefined : EMPTY_PROVIDERS_HINT}
                      onChange={(event) => updateSettings({ defaultProvider: event.target.value })}
                    >
                      {modelOptions.length === 0 ? (
                        <option value="">{EMPTY_PROVIDERS_HINT}</option>
                      ) : (
                        modelOptions.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.display_name}
                          </option>
                        ))
                      )}
                    </select>
                    <button type="button" disabled={probing} onClick={() => void refreshHealth()}>
                      {probing ? "检测中" : "重新探活"}
                    </button>
                  </div>
                </label>
                {modelOptions.length === 0 ? <p className="cdm-note">{EMPTY_PROVIDERS_HINT}</p> : null}
                {selectedDefault && defaultEfforts.length > 0 ? (
                  <label className="cdm-field">
                    <span>Thinking effort</span>
                    <select
                      value={
                        defaultEfforts.includes(currentDefaultEffort)
                          ? currentDefaultEffort
                          : defaultEfforts[0]
                      }
                      onChange={(event) =>
                        setModelReasoningEffort(
                          selectedDefault,
                          event.target.value as ReasoningEffortSetting,
                        )
                      }
                    >
                      {defaultEfforts.map((level) => (
                        <option key={level} value={level}>
                          {formatEffortLabel(level)}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : null}
                <label className="cdm-field">
                  <span>超时（秒）</span>
                  <input
                    type="number"
                    min={TIMEOUT_MIN_SECONDS}
                    max={TIMEOUT_MAX_SECONDS}
                    step={1}
                    value={timeoutSeconds}
                    onChange={(event) => {
                      const value = Number(event.target.value);
                      if (!Number.isInteger(value)) return;
                      if (value < TIMEOUT_MIN_SECONDS || value > TIMEOUT_MAX_SECONDS) return;
                      updateSettings({ timeoutSeconds: value });
                    }}
                  />
                </label>
                <p className="cdm-note">下拉只列出探活通过的模型。当前会话模型：{provider}</p>
                <p className="cdm-note">
                  内核当前生效思考强度：
                  {reasoningEffort && reasoningEffort.provider === provider
                    ? reasoningEffort.effort
                    : "（发送消息后由对话内核确认；仅对支持思考档位的模型生效）"}
                </p>

                <section className="cdm-provider-block" aria-label="模型接口">
                  <h3>模型接口</h3>
                  <p className="cdm-note">内置只读；密钥只写入本机 ~/.cdm-ir，不进导出、不回显。</p>
                  <ul className="cdm-provider-list">
                    {builtinRows.map((item) => (
                      <li key={item.id}>
                        <strong>{item.display_name}</strong>
                        <span>{item.id}</span>
                        <em>{item.available === false ? "密钥或二进制未就绪" : "可选"}</em>
                      </li>
                    ))}
                  </ul>

                  <label className="cdm-field">
                    <span>DeepSeek API Key</span>
                    <div className="cdm-inline">
                      <input
                        type="password"
                        autoComplete="off"
                        value={deepseekKey}
                        placeholder={slotNote(deepseekSlot)}
                        onChange={(event) => setDeepseekKey(event.target.value)}
                      />
                      <button type="button" onClick={() => void saveDeepseek()}>
                        保存
                      </button>
                    </div>
                  </label>

                  <h4>自定义端点</h4>
                  <ul className="cdm-provider-list">
                    {customRows.length === 0 ? <li className="cdm-note">尚无自定义端点</li> : null}
                    {customRows.map((item) => {
                      const slot = slots.find((entry) => entry.id === item.id);
                      return (
                        <li key={item.id}>
                          <strong>{item.display_name}</strong>
                          <span>{item.id} · {item.model}</span>
                          <em>{slotNote(slot)}</em>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingId(item.id);
                              setCustomForm({
                                id: item.id,
                                display_name: item.display_name,
                                base_url: item.base_url,
                                model: item.model,
                                timeout_seconds: item.timeout_seconds,
                                api_key: "",
                              });
                            }}
                          >
                            编辑
                          </button>
                          <button type="button" onClick={() => void removeCustom(item.id)}>
                            删除
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                  <label className="cdm-field">
                    <span>id</span>
                    <input
                      type="text"
                      value={customForm.id}
                      disabled={Boolean(editingId)}
                      placeholder="my-proxy"
                      onChange={(event) => setCustomForm({ ...customForm, id: event.target.value })}
                    />
                  </label>
                  <label className="cdm-field">
                    <span>显示名</span>
                    <input
                      type="text"
                      value={customForm.display_name}
                      placeholder="院内代理"
                      onChange={(event) =>
                        setCustomForm({ ...customForm, display_name: event.target.value })
                      }
                    />
                  </label>
                  <label className="cdm-field">
                    <span>base_url</span>
                    <input
                      type="text"
                      value={customForm.base_url}
                      placeholder="https://llm.example.com/v1"
                      onChange={(event) =>
                        setCustomForm({ ...customForm, base_url: event.target.value })
                      }
                    />
                  </label>
                  <label className="cdm-field">
                    <span>model</span>
                    <input
                      type="text"
                      value={customForm.model}
                      placeholder="deepseek-chat"
                      onChange={(event) => setCustomForm({ ...customForm, model: event.target.value })}
                    />
                  </label>
                  <label className="cdm-field">
                    <span>超时（秒）</span>
                    <input
                      type="number"
                      min={15}
                      max={600}
                      value={customForm.timeout_seconds}
                      onChange={(event) =>
                        setCustomForm({
                          ...customForm,
                          timeout_seconds: Number(event.target.value) || 180,
                        })
                      }
                    />
                  </label>
                  <label className="cdm-field">
                    <span>API Key</span>
                    <input
                      type="password"
                      autoComplete="off"
                      value={customForm.api_key}
                      placeholder="保存后写入凭据槽，不回显"
                      onChange={(event) => setCustomForm({ ...customForm, api_key: event.target.value })}
                    />
                  </label>
                  <div className="cdm-inline">
                    <button type="button" onClick={() => void saveCustom()}>
                      {editingId ? "更新端点" : "新增端点"}
                    </button>
                    {editingId ? (
                      <button
                        type="button"
                        onClick={() => {
                          setEditingId(null);
                          setCustomForm(EMPTY_CUSTOM);
                        }}
                      >
                        取消编辑
                      </button>
                    ) : null}
                  </div>
                  {status ? <p className="cdm-note">{status}</p> : null}
                </section>
              </>
            ) : null}
            {section === "about" ? (
              <dl className="cdm-about">
                <dt>产品</dt>
                <dd>Cadh</dd>
                <dt>桥版本</dt>
                <dd>{health?.version ?? "未知"}</dd>
                <dt>Python</dt>
                <dd>{health?.python ?? "未知"}</dd>
                <dt>绑定</dt>
                <dd>{health?.bind ?? "未知"}</dd>
                <dt>cursor-agent</dt>
                <dd>{probeLabel(providers?.["cursor-cli"])}</dd>
                <dt>codex</dt>
                <dd>{probeLabel(providers?.["codex-cli"])}</dd>
                <dt>deepseek key</dt>
                <dd>{slotNote(deepseekSlot)}</dd>
              </dl>
            ) : null}
          </div>
        </div>
        <footer className="cdm-settings-foot">
          <button type="button" onClick={() => exportSettingsJson(loadSettings())}>
            导出 JSON
          </button>
          <button type="button" onClick={() => fileRef.current?.click()}>
            导入 JSON
          </button>
          <button type="button" onClick={() => resetSettings()}>
            恢复默认
          </button>
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            hidden
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (!file) return;
              void file.text().then((text) => {
                try {
                  updateSettings(parseSettings(JSON.parse(text)));
                } catch {
                  /* discard illegal file */
                }
              });
            }}
          />
        </footer>
      </div>
    </div>
  );
}
