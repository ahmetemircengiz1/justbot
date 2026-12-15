// The hosted chat page's entry: /w/{widget_id}#k=pk_... (the publishable key travels in the
// fragment, which no request carries, so it reaches no server log), ?bot= and ?lang= optional.

import { Api, ApiError, type WidgetConfig } from "./api";
import { startBridge } from "./bridge/page";
import { ChatApp } from "./app";
import { messages, pickLanguage } from "./i18n";
import { SessionKeeper, subjectFor } from "./session";
import { turnstile } from "./turnstile";

const WIDGET_PATH = /^\/w\/(wdg_[0-9A-Za-z]{22})\/?$/;

export function readLocation(loc: Pick<Location, "pathname" | "search" | "hash">): {
  widgetId: string | null;
  key: string | null;
  botId: string | null;
  lang: string | null;
} {
  const widgetId = WIDGET_PATH.exec(loc.pathname)?.[1] ?? null;
  const fragment = new URLSearchParams(loc.hash.replace(/^#/, ""));
  const query = new URLSearchParams(loc.search);
  const key = fragment.get("k");
  return {
    widgetId,
    key: key && /^pk_[0-9A-Za-z_-]{8,60}$/.test(key) ? key : null,
    botId: query.get("bot"),
    lang: query.get("lang"),
  };
}

/** The page embedding this one, as an origin; null when opened directly (link, QR, WebView). */
export function embeddingOrigin(win: Window): string | null {
  if (win.top === win) return null;
  const ancestors = win.location.ancestorOrigins;
  // A masked parent shows as "null": no origin, the same as an empty referrer.
  if (ancestors && ancestors.length > 0) return originOf(ancestors[0] ?? "");
  return originOf(win.document.referrer);
}

/** A referrer URL reduced to its origin here, so a long page address is never sent. */
export function originOf(referrer: string): string | null {
  if (!referrer) return null;
  try {
    const origin = new URL(referrer).origin;
    return origin === "null" ? null : origin;
  } catch {
    return null;
  }
}

/** No session opens without a human check (SEC-064): with no site key configured the page says
 * the chat is unavailable once, instead of failing the check on every question. */
export function canOpenSessions(config: Pick<WidgetConfig, "human_check">): boolean {
  return config.human_check.site_key.trim() !== "";
}

function fatal(root: HTMLElement, text: string): void {
  root.replaceChildren();
  const p = document.createElement("p");
  p.className = "jb-fatal";
  p.setAttribute("role", "alert");
  p.textContent = text;
  root.append(p);
}

async function start(): Promise<void> {
  const root = document.getElementById("jb-root");
  if (!root) return;
  const apiOrigin = document.querySelector<HTMLMetaElement>('meta[name="justbot-api"]')?.content ?? "";
  const where = readLocation(window.location);
  const guess = pickLanguage(where.lang, navigator.languages ?? [], "tr", []);
  root.textContent = messages(guess).loading;
  if (!where.widgetId || !where.key || !/^https?:\/\/[^/]+$/.test(apiOrigin)) {
    fatal(root, messages(guess).errorKey);
    return;
  }
  const api = new Api(apiOrigin);
  let config;
  try {
    config = await api.config(where.widgetId);
  } catch (error) {
    fatal(root, messages(guess)[error instanceof ApiError && error.status === 404 ? "errorKey" : "errorUnavailable"]);
    return;
  }
  const lang = pickLanguage(where.lang, navigator.languages ?? [], config.theme.default_language, config.languages);
  if (!canOpenSessions(config)) {
    fatal(root, messages(lang).errorUnavailable);
    return;
  }
  let app: ChatApp | null = null;
  let storage: Storage | null = null;
  try {
    storage = window.localStorage;
  } catch {
    storage = null;
  }
  const embedOrigin = embeddingOrigin(window);
  const session = new SessionKeeper({
    api,
    key: where.key,
    embedOrigin,
    subject: subjectFor(config.id, storage, (bytes) => crypto.getRandomValues(bytes)),
    humanCheck: () => turnstile(config.human_check.site_key, config.human_check.mode, (app as ChatApp).checkHost),
    now: () => Date.now(),
    setTimer: (fn, ms) => window.setTimeout(fn, ms),
    clearTimer: (handle) => window.clearTimeout(handle as number),
    onUsage: (usage) => app?.setUsage(usage),
  });
  app = new ChatApp({ doc: document, root, api, config, session, lang, botId: where.botId });
  app.render();
  const chat = app;
  const bridge = startBridge(window, embedOrigin, {
    embedded: () => chat.setEmbedded(() => bridge?.close()),
    ask: (text, taken) => chat.askFromHost(text, taken),
  });
  // Opened ahead of the first question: the check runs while the asker reads the page.
  session.token().catch(() => undefined);
}

if (typeof window !== "undefined" && document.getElementById("jb-root")) {
  void start();
}
