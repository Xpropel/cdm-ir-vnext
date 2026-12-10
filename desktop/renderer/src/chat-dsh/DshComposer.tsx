import { Fragment, useEffect, useRef, useState } from "react";
import {
  applyAvailableProviders,
  cancelChat,
  EMPTY_PROVIDERS_HINT,
  sendMessage,
  setComposer,
  setModelReasoningEffort,
  setProvider,
  useApp,
} from "../state/store";
import {
  formatEffortLabel,
  type ReasoningEffortSetting,
} from "../settings/storage";
import { shouldSendOnEnter } from "./composerKeys";
import { t } from "./t";
import {
  availableProviders,
  listProviders,
  PROVIDERS_CHANGED_EVENT,
  type ProviderCatalogItem,
} from "../api/bridge";
import css from "./vendor/conversation/InputBar.module.css";

function SendArrow() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M8 12.5V3.5M8 3.5 4.2 7.2M8 3.5l3.8 3.7" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function StopSquare() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true">
      <rect x="2.2" y="2.2" width="7.6" height="7.6" rx="1.4" />
    </svg>
  );
}

function ChevronDown() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
      <path d="M3 4.5 6 7.5 9 4.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CheckMark() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M3.5 8.5 6.6 11.6 12.6 4.8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function ChevronLeft() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M9.8 3.8 5.6 8l4.2 4.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function vendorGroupKey(item: ProviderCatalogItem): string {
  if (item.vendor_group) return item.vendor_group;
  const id = item.id.toLowerCase();
  if (id.startsWith("bailian-")) return "dashscope.aliyuncs.com";
  if (id.startsWith("deepseek-")) return "api.deepseek.com";
  return item.kind || "other";
}

export function DshComposer({ hero }: { hero: boolean }) {
  const {
    composer,
    sending,
    sessionStatus,
    provider,
    preferredReasoningEffort,
    reasoningEffortByProvider,
  } = useApp();
  const running = sending || sessionStatus === "running";
  const empty = !composer.trim();
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const mirrorRef = useRef<HTMLDivElement | null>(null);
  const pickerRef = useRef<HTMLDivElement | null>(null);
  const [items, setItems] = useState<ProviderCatalogItem[]>([]);
  const [menuOpen, setMenuOpen] = useState(false);
  const [editingProviderId, setEditingProviderId] = useState<string | null>(null);

  useEffect(() => {
    const load = (): void => {
      void listProviders()
        .then((result) => {
          const rows = availableProviders(result.providers ?? []);
          setItems(rows);
          applyAvailableProviders(rows);
        })
        .catch(() => undefined);
    };
    load();
    // 首屏可能早于 bridge 的健康探针完成：稍后重试，避免误显示「无可用模型」
    const retries = [2500, 8000, 20000, 35000].map((ms) => window.setTimeout(load, ms));
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => {
      for (const timer of retries) window.clearTimeout(timer);
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
    };
  }, []);

  useEffect(() => {
    const mirror = mirrorRef.current;
    if (mirror) mirror.textContent = composer || " ";
  }, [composer]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!pickerRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
        setEditingProviderId(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (editingProviderId) {
        setEditingProviderId(null);
      } else {
        setMenuOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [menuOpen, editingProviderId]);

  const options = availableProviders(items);
  const selectedItem = options.find((item) => item.id === provider) ?? null;
  const editingItem = editingProviderId
    ? (options.find((item) => item.id === editingProviderId) ?? null)
    : null;

  const activeEffortFor = (item: ProviderCatalogItem): string => {
    const supported = item.reasoning_efforts ?? [];
    const saved = reasoningEffortByProvider[item.id];
    if (saved && supported.includes(saved)) return saved;
    if (item.default_reasoning_effort && supported.includes(item.default_reasoning_effort)) {
      return item.default_reasoning_effort;
    }
    if (supported.includes(preferredReasoningEffort)) return preferredReasoningEffort;
    return supported[0] ?? "";
  };

  return (
    <form
      className={hero ? `${css.root} ${css.hero}` : css.root}
      onSubmit={(event) => {
        event.preventDefault();
        if (running) {
          void cancelChat();
          return;
        }
        void sendMessage();
      }}
    >
      <div className={css.card} data-dsh-composer-card="">
        <div className={css.scroll}>
          <div className={css.grow}>
            <div ref={mirrorRef} className={css.mirror} aria-hidden>
              {composer || " "}
            </div>
            <textarea
              ref={inputRef}
              className={css.input}
              style={{ color: "var(--dsw-alias-label-primary)" }}
              rows={1}
              value={composer}
              placeholder={hero ? t("placeholder.hero") : t("placeholder.default")}
              onChange={(event) => setComposer(event.target.value)}
              onKeyDown={(event) => {
                if (!shouldSendOnEnter(event)) return;
                event.preventDefault();
                if (!running) void sendMessage();
              }}
            />
          </div>
        </div>
        <div className={css.row}>
          <div className={css.tools} />
          <div className={css.trailing}>
            <div ref={pickerRef} className="dsh-model-picker">
              <button
                type="button"
                className="dsh-model-trigger"
                aria-label="模型"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                disabled={options.length === 0}
                title={options.length ? undefined : EMPTY_PROVIDERS_HINT}
                onClick={() => {
                  setMenuOpen((prev) => {
                    const next = !prev;
                    if (!next) setEditingProviderId(null);
                    return next;
                  });
                }}
              >
                <span className="dsh-model-trigger-label">
                  {selectedItem ? selectedItem.display_name : EMPTY_PROVIDERS_HINT}
                </span>
                <ChevronDown />
              </button>

              {menuOpen && options.length > 0 ? (
                <div className="dsh-model-menu" role="menu" aria-label="选择模型">
                  {editingItem && editingItem.reasoning_efforts?.length ? (
                    <div className="dsh-model-effort-panel">
                      <button
                        type="button"
                        className="dsh-model-edit-back"
                        onClick={() => setEditingProviderId(null)}
                      >
                        <ChevronLeft />
                        <span>{editingItem.display_name}</span>
                      </button>
                      <div className="dsh-model-divider" role="separator" />
                      {editingItem.reasoning_efforts.map((level) => {
                        const isActive = activeEffortFor(editingItem) === level;
                        return (
                          <button
                            key={level}
                            type="button"
                            role="menuitemradio"
                            aria-checked={isActive}
                            className="dsh-model-effort-option"
                            data-selected={isActive ? "true" : undefined}
                            onClick={() => {
                              setModelReasoningEffort(
                                editingItem.id,
                                level as ReasoningEffortSetting,
                              );
                              setProvider(editingItem.id);
                              setEditingProviderId(null);
                              setMenuOpen(false);
                            }}
                          >
                            <span className="dsh-model-check" aria-hidden="true">
                              {isActive ? <CheckMark /> : null}
                            </span>
                            <span className="dsh-model-effort-label">
                              {formatEffortLabel(level)}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    options.map((item, idx) => {
                      const prevGroup = idx > 0 ? vendorGroupKey(options[idx - 1]) : null;
                      const currGroup = vendorGroupKey(item);
                      const showDivider = prevGroup !== null && prevGroup !== currGroup;
                      const isSelected = item.id === provider;
                      const hasEfforts = Boolean(item.reasoning_efforts?.length);
                      return (
                        <Fragment key={item.id}>
                          {showDivider ? (
                            <div className="dsh-model-divider" role="separator" />
                          ) : null}
                          <div
                            className="dsh-model-row"
                            data-selected={isSelected ? "true" : undefined}
                          >
                            <button
                              type="button"
                              role="menuitemradio"
                              aria-checked={isSelected}
                              className="dsh-model-option"
                              onClick={() => {
                                setProvider(item.id);
                                setEditingProviderId(null);
                                setMenuOpen(false);
                              }}
                            >
                              <span className="dsh-model-check" aria-hidden="true">
                                {isSelected ? <CheckMark /> : null}
                              </span>
                              <span className="dsh-model-option-name">{item.display_name}</span>
                            </button>
                            {hasEfforts ? (
                              <button
                                type="button"
                                className="dsh-model-edit-btn"
                                aria-label={`Edit ${item.display_name}`}
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setEditingProviderId(item.id);
                                }}
                              >
                                Edit
                              </button>
                            ) : null}
                          </div>
                        </Fragment>
                      );
                    })
                  )}
                </div>
              ) : null}
            </div>
            {running ? (
              <button type="submit" className={css.primary} aria-label={t("input.stop")}>
                <StopSquare />
              </button>
            ) : (
              <button type="submit" className={css.primary} disabled={empty} aria-label={t("input.send")}>
                <SendArrow />
              </button>
            )}
          </div>
        </div>
      </div>
    </form>
  );
}
