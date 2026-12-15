// widget.js (Spec 05 section 5.1, API-030..032, SEC-103): the floating button an institution puts
// on its own site. It draws only the button, in a closed shadow root; the chat itself is the
// hosted page in a sandboxed iframe, made on the first open. Nothing the asker reads or writes in
// the chat ever reaches the host page (API-031).

import { firstLang, loaderMessages, type LoaderLang, type LoaderMessages } from "./i18n";
import { LOADER_CSS } from "./styles";
import { askText, parsePageMessage, wire, type LoaderMessage } from "../bridge/protocol";

const WIDGET_ID = /^wdg_[0-9A-Za-z]{22}$/;
const KEY = /^pk_(live|test)_[0-9A-Za-z]{28}$/;
const BOT_ID = /^bot_[0-9A-Za-z]{22}$/;
const COLOR = /^#[0-9A-Fa-f]{6}$/;
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
// SEC-103. No allow-forms: the page has no forms; no allow-top-navigation: it can never move the host page.
export const SANDBOX = "allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox";
// The page reads the embedding origin from the referrer where the browser has no
// location.ancestorOrigins (Firefox); the element's own policy outranks a host page's no-referrer.
export const FRAME_REFERRER_POLICY = "strict-origin-when-cross-origin";

export interface LoaderOptions {
  /** The chat origin widget.js was loaded from: the only origin the frame and its messages may have. */
  chatOrigin: string;
  widgetId: string;
  key: string;
  botId: string | null;
  lang: string | null;
}

export interface LoaderTheme {
  primary_color: string;
  on_primary: string;
  position: "right" | "left";
  default_language: LoaderLang;
}

/** The chat origin from the script's own address: https, or plain http on a local machine only. */
export function chatOriginOf(src: string): string | null {
  let url: URL;
  try {
    url = new URL(src);
  } catch {
    return null;
  }
  if (url.username || url.password) return null;
  if (url.protocol === "https:" || (url.protocol === "http:" && LOCAL_HOSTS.has(url.hostname))) return url.origin;
  return null;
}

/** The embed snippet's attributes, each checked against its exact shape; null if any is wrong. */
export function readScript(script: HTMLOrSVGScriptElement | null): LoaderOptions | null {
  // By name, not instanceof: an SVG <script> has no `src` and is refused all the same.
  if (!script || script.localName !== "script" || script.namespaceURI !== "http://www.w3.org/1999/xhtml") return null;
  const html = script as HTMLScriptElement;
  if (!html.src) return null;
  const chatOrigin = chatOriginOf(html.src);
  const widgetId = html.dataset.widget ?? "";
  const key = html.dataset.key ?? "";
  const botId = html.dataset.bot ?? null;
  if (!chatOrigin || !WIDGET_ID.test(widgetId) || !KEY.test(key)) return null;
  if (botId !== null && !BOT_ID.test(botId)) return null;
  const lang = html.dataset.lang ?? null;
  return { chatOrigin, widgetId, key, botId, lang: lang === "tr" || lang === "en" ? lang : null };
}

export function parseTheme(data: unknown): LoaderTheme | null {
  if (typeof data !== "object" || data === null) return null;
  const raw = data as Record<string, unknown>;
  const { primary_color, on_primary, position, default_language } = raw;
  if (typeof primary_color !== "string" || !COLOR.test(primary_color)) return null;
  if (typeof on_primary !== "string" || !COLOR.test(on_primary)) return null;
  if (position !== "right" && position !== "left") return null;
  if (default_language !== "tr" && default_language !== "en") return null;
  return { primary_color, on_primary, position, default_language };
}

/** The hosted page's address. The key goes in the fragment, which no request carries. `lang`
 * only when the snippet or the host page names one: otherwise the page picks from the
 * visitor's browser, then the widget's default, as it does when opened directly. */
export function frameUrl(options: LoaderOptions, lang: LoaderLang | null): string {
  const url = new URL(`/w/${options.widgetId}`, options.chatOrigin);
  if (lang) url.searchParams.set("lang", lang);
  if (options.botId) url.searchParams.set("bot", options.botId);
  url.hash = `k=${options.key}`;
  return url.href;
}

export interface JustbotApi {
  open(): void;
  close(): void;
  ask(text: string): boolean;
}

const SVG = "http://www.w3.org/2000/svg";
const MAX_QUEUED = 10;

export class Launcher {
  private readonly doc: Document;
  private readonly button: HTMLButtonElement;
  private readonly t: LoaderMessages;
  private frame: HTMLIFrameElement | null = null;
  private ready = false;
  private pending: string | null = null;
  private opened = false;
  private readonly lang: LoaderLang | null;

  constructor(
    private readonly win: Window,
    private readonly options: LoaderOptions,
    private readonly theme: LoaderTheme,
    private readonly shadow: ShadowRoot,
  ) {
    this.doc = win.document;
    // The chat's language: data-lang, else the host page's own lang (the page it sits on).
    this.lang = firstLang(options.lang, this.doc.documentElement.lang);
    // The button's: the same, else the visitor's browser, else the widget's default.
    const nav = win.navigator;
    this.t = loaderMessages[firstLang(this.lang, ...(nav.languages ?? []), nav.language, theme.default_language) ?? "tr"];
    this.button = this.doc.createElement("button");
    this.button.type = "button";
    this.button.className = `jb-launcher jb-${theme.position}`;
    this.button.style.setProperty("--jb-primary", theme.primary_color);
    this.button.style.setProperty("--jb-on-primary", theme.on_primary);
    this.button.addEventListener("click", () => (this.opened ? this.close() : this.open()));
    this.button.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.opened) this.close();
    });
    shadow.append(this.button);
    this.drawButton();
    win.addEventListener("message", (event) => this.onMessage(event));
  }

  readonly api: JustbotApi = Object.freeze({
    open: () => this.open(),
    close: () => this.close(),
    ask: (text: string) => this.ask(text),
  });

  /** Puts the launcher's element on the page (again, if the site removed it). */
  attach(): void {
    const host = this.shadow.host;
    if (!host.isConnected) this.doc.documentElement.append(host);
  }

  open(): void {
    const frame = this.frame ?? this.makeFrame();
    frame.hidden = false;
    this.opened = true;
    this.drawButton();
    frame.focus();
  }

  close(): void {
    if (!this.opened || !this.frame) return;
    this.frame.hidden = true;
    this.opened = false;
    this.drawButton();
    this.button.focus();
  }

  /** Opens the chat and asks `text` there once the page is ready; false (nothing done) for a
   * value that is not a 1..1000 character question. Only the latest unsent question is kept. */
  ask(text: string): boolean {
    const question = askText(text);
    if (question === null) return false;
    this.pending = question;
    this.open();
    this.flush();
    return true;
  }

  private makeFrame(): HTMLIFrameElement {
    const frame = this.doc.createElement("iframe");
    frame.className = `jb-frame jb-${this.theme.position}`; // the same corner as the button
    frame.id = "jb-frame";
    frame.title = this.t.frameTitle;
    frame.setAttribute("sandbox", SANDBOX);
    frame.setAttribute("referrerpolicy", FRAME_REFERRER_POLICY);
    frame.setAttribute("allow", "");
    frame.src = frameUrl(this.options, this.lang);
    this.button.setAttribute("aria-controls", frame.id);
    this.shadow.append(frame);
    this.frame = frame;
    return frame;
  }

  private onMessage(event: MessageEvent): void {
    // Exact origin and the exact window: a message from any other frame or site is dropped.
    if (!this.frame || event.source !== this.frame.contentWindow || event.origin !== this.options.chatOrigin) return;
    const message = parsePageMessage(event.data);
    if (!message) return;
    if (message.type === "ready") {
      // Also after a reload of the frame: link again and send a question not yet taken.
      this.ready = true;
      this.post({ type: "init" });
      this.flush();
    } else if (message.type === "taken") {
      // Only the question it names: a later one asked meanwhile still waits.
      if (message.text === this.pending) this.pending = null;
    } else {
      this.close();
    }
  }

  /** Sends the waiting question. It stays waiting until the page answers `taken`: a page that
   * was reloading had no listener yet, and its next `ready` sends it again. */
  private flush(): void {
    if (!this.ready || this.pending === null) return;
    this.post({ type: "ask", text: this.pending });
  }

  private post(message: LoaderMessage): void {
    this.frame?.contentWindow?.postMessage(wire(message), this.options.chatOrigin);
  }

  private drawButton(): void {
    this.button.setAttribute("aria-expanded", String(this.opened));
    this.button.setAttribute("aria-label", this.opened ? this.t.close : this.t.open);
    const svg = this.doc.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const path = this.doc.createElementNS(SVG, "path");
    path.setAttribute(
      "d",
      this.opened ? "M6 6l12 12M18 6L6 18" : "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
    );
    svg.append(path);
    this.button.replaceChildren(svg);
  }
}

/** Mounts the launcher in a closed shadow root on its own element, after the theme arrives. The
 * element goes on <html>, not <body>: sites that swap <body> on navigation (Turbo, pjax) keep it. */
export function mount(win: Window, options: LoaderOptions, theme: LoaderTheme): Launcher {
  const doc = win.document;
  const host = doc.createElement("justbot-launcher");
  const shadow = host.attachShadow({ mode: "closed" });
  const Sheet = (win as Window & { CSSStyleSheet?: typeof CSSStyleSheet }).CSSStyleSheet;
  if ("adoptedStyleSheets" in shadow && typeof Sheet === "function" && "replaceSync" in Sheet.prototype) {
    const sheet = new Sheet();
    sheet.replaceSync(LOADER_CSS);
    shadow.adoptedStyleSheets = [sheet];
  } else {
    const style = doc.createElement("style");
    style.textContent = LOADER_CSS;
    shadow.append(style);
  }
  const launcher = new Launcher(win, options, theme, shadow);
  launcher.attach();
  return launcher;
}

export type FetchLike = (url: string, init: RequestInit) => Promise<Pick<Response, "ok" | "status" | "json">>;

/** The platform's default look (services/widgets/fields.py DEFAULT_THEME), for a busy theme answer. */
export const DEFAULT_THEME: LoaderTheme = {
  primary_color: "#1F4E79",
  on_primary: "#FFFFFF",
  position: "right",
  default_language: "tr",
};

/** The widget's button theme from the chat origin. The answer comes only for a site the widget
 * may be embedded in: elsewhere it is a readable 404 and no button is drawn. When the chat
 * origin is busy or failing (429, 5xx, no answer) the button is drawn with the default look. */
export async function fetchTheme(fetchFn: FetchLike, options: LoaderOptions): Promise<LoaderTheme | null> {
  try {
    const response = await fetchFn(`${options.chatOrigin}/widget/v1/config/${options.widgetId}`, {
      method: "GET",
      mode: "cors",
      credentials: "omit",
      cache: "default",
      referrerPolicy: "strict-origin-when-cross-origin",
    });
    if (response.ok) return parseTheme(await response.json());
    // A readable 404 (or other 4xx): the widget is not for this site, or gone. No button.
    return response.status >= 500 || response.status === 429 ? DEFAULT_THEME : null;
  } catch {
    // The browser hides the answer: a network error or a 5xx from a proxy, without CORS headers
    // (every refusal of the theme endpoint carries them). Busy, not refused: the default button.
    // On a site the widget does not allow, the frame is still refused by frame-ancestors.
    return DEFAULT_THEME;
  }
}

const RETRY = Symbol.for("justbot.loader.retry");
type OwnApi = JustbotApi & { readonly [RETRY]?: (fetchFn: FetchLike) => Promise<Launcher | null> };

/** The whole start: one global, `window.Justbot`, defined once and never overwritten. When the
 * script runs again on the same page (a site that re-runs scripts on navigation), the first run
 * puts its button back, or tries the theme again if it had none. */
export async function boot(win: Window, script: HTMLOrSVGScriptElement | null, fetchFn: FetchLike): Promise<Launcher | null> {
  // An own global only: an element with id="Justbot" also shows as window.Justbot (named
  // access, on the prototype chain) and must not keep the button away; our property shadows it.
  const own = Object.getOwnPropertyDescriptor(win, "Justbot");
  if (own !== undefined) {
    const retry = typeof own.value === "object" && own.value !== null ? (own.value as OwnApi)[RETRY] : undefined;
    return typeof retry === "function" ? retry(fetchFn) : null; // someone else's Justbot: left alone
  }
  const options = readScript(script);
  if (!options) return null;
  const queued: ((ready: Launcher) => void)[] = [];
  let launcher: Launcher | null = null;
  let attempt: Promise<Launcher | null> | null = null;
  // Calls made before the theme arrives are kept (a few) and replayed in order once the button exists.
  const later = (call: (ready: Launcher) => void) => {
    if (launcher) call(launcher);
    else if (queued.length < MAX_QUEUED) queued.push(call);
  };
  const start = async (fetchNow: FetchLike): Promise<Launcher | null> => {
    const theme = await fetchTheme(fetchNow, options);
    if (!theme) return null;
    if (win.document.readyState === "loading") {
      await new Promise<void>((resolve) => win.document.addEventListener("DOMContentLoaded", () => resolve(), { once: true }));
    }
    const mounted = mount(win, options, theme);
    launcher = mounted;
    for (const call of queued.splice(0)) call(mounted);
    return mounted;
  };
  const retry = (fetchNow: FetchLike): Promise<Launcher | null> => {
    if (launcher) {
      launcher.attach();
      return Promise.resolve(launcher);
    }
    attempt ??= start(fetchNow).finally(() => {
      attempt = null;
    });
    return attempt;
  };
  const api: OwnApi = Object.freeze({
    open: () => later((ready) => ready.open()),
    close: () => later((ready) => ready.close()),
    ask: (text: string) => {
      if (askText(text) === null) return false;
      later((ready) => void ready.ask(text));
      return true;
    },
    [RETRY]: retry,
  });
  Object.defineProperty(win, "Justbot", { value: api, writable: false, enumerable: false, configurable: false });
  return retry(fetchFn);
}
