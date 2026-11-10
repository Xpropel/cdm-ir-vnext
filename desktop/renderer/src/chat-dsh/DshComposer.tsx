import { useEffect, useRef } from "react";
import {
  applyAvailableProviders,
  cancelChat,
  EMPTY_PROVIDERS_HINT,
  sendMessage,
  setComposer,
  setProvider,
  useApp,
} from "../state/store";
import { shouldSendOnEnter } from "./composerKeys";
import { t } from "./t";
import {
  availableProviders,
  listProviders,
  PROVIDERS_CHANGED_EVENT,
  type ProviderCatalogItem,
} from "../api/bridge";
import { useState } from "react";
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

export function DshComposer({ hero }: { hero: boolean }) {
  const { composer, sending, sessionStatus, provider } = useApp();
  const running = sending || sessionStatus === "running";
  const empty = !composer.trim();
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const mirrorRef = useRef<HTMLDivElement | null>(null);
  const [items, setItems] = useState<ProviderCatalogItem[]>([]);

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
    // 首屏可能早于 bridge 的健康探针完成：稍后重试两次，避免误显示「无可用模型」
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

  const options = availableProviders(items);
  const selected = options.some((item) => item.id === provider) ? provider : "";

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
            <select
              className={css.select}
              aria-label="模型"
              title={options.length ? undefined : EMPTY_PROVIDERS_HINT}
              value={selected}
              onChange={(event) => setProvider(event.target.value)}
            >
              {options.length === 0 ? (
                <option value="">{EMPTY_PROVIDERS_HINT}</option>
              ) : (
                options.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.display_name}
                  </option>
                ))
              )}
            </select>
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
