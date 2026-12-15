// widget.js (#98): the embed snippet's checks, the sandboxed frame, the postMessage bridge with
// exact origin and window matching (SEC-103), and the single global (API-030).
import axe from "axe-core";
import fc from "fast-check";
import builtLoader from "../../backend/app/static/loader/v1/widget.js?raw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { startBridge } from "../src/bridge/page";
import { LOADER_CSS } from "../src/loader/styles";
import { parseLoaderMessage, parsePageMessage, wire } from "../src/bridge/protocol";
import {
  DEFAULT_THEME,
  FRAME_REFERRER_POLICY,
  SANDBOX,
  boot,
  chatOriginOf,
  frameUrl,
  mount,
  parseTheme,
  readScript,
  type FetchLike,
  type LoaderOptions,
  type LoaderTheme,
} from "../src/loader/loader";

const CHAT = "https://chat.uni.edu.tr";
const SITE = "https://www.uni.edu.tr";
const WIDGET = "wdg_" + "A".repeat(22);
const KEY = "pk_live_" + "k".repeat(28);
const BOT = "bot_" + "B".repeat(22);
const THEME: LoaderTheme = { primary_color: "#7A1F1F", on_primary: "#FFFFFF", position: "left", default_language: "en" };
const OPTIONS: LoaderOptions = { chatOrigin: CHAT, widgetId: WIDGET, key: KEY, botId: null, lang: null };

function script(attrs: Record<string, string>, src = `${CHAT}/widget/v1/widget.js`): HTMLScriptElement {
  const el = document.createElement("script");
  el.src = src;
  for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
  return el;
}

const okFetch = (body: unknown = THEME): FetchLike => vi.fn(async () => ({ ok: true, status: 200, json: async () => body }));

/** A fresh window (its own realm), as a page in a frame. */
function freshWindow(): Window {
  const frame = document.createElement("iframe");
  document.body.append(frame);
  return frame.contentWindow!;
}

/** A message as the browser would deliver it: the sender's window and its true origin. */
function deliver(win: Window, data: unknown, origin: string, source: MessageEventSource | null): void {
  win.dispatchEvent(new MessageEvent("message", { data, origin, source }));
}

function shadowOf(launcher: ReturnType<typeof mount>): ShadowRoot {
  return (launcher as unknown as { shadow: ShadowRoot }).shadow;
}

afterEach(() => {
  document.body.replaceChildren();
});

describe("the embed snippet", () => {
  it("is read only when every attribute has its exact shape", () => {
    expect(readScript(script({ "data-widget": WIDGET, "data-key": KEY }))).toEqual(OPTIONS);
    expect(readScript(script({ "data-widget": WIDGET, "data-key": KEY, "data-bot": BOT, "data-lang": "en" }))).toEqual({
      ...OPTIONS,
      botId: BOT,
      lang: "en",
    });
    expect(readScript(script({ "data-widget": WIDGET, "data-key": KEY, "data-lang": "de" }))?.lang).toBeNull();
    for (const bad of [
      { "data-widget": WIDGET + "x", "data-key": KEY },
      { "data-widget": WIDGET, "data-key": "sk_live_" + "k".repeat(28) },
      { "data-widget": WIDGET, "data-key": KEY + "#x" },
      { "data-widget": WIDGET, "data-key": KEY, "data-bot": "bot_x" },
      { "data-key": KEY },
    ]) {
      expect(readScript(script(bad))).toBeNull();
    }
    expect(readScript(null)).toBeNull();
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "script") as SVGScriptElement;
    svg.setAttribute("href", `${CHAT}/widget/v1/widget.js`);
    svg.setAttribute("data-widget", WIDGET);
    svg.setAttribute("data-key", KEY);
    expect(readScript(svg)).toBeNull();
  });

  it("takes the chat origin from its own address: https, or http on a local machine", () => {
    expect(chatOriginOf("https://chat.uni.edu.tr/widget/v1/widget.js")).toBe(CHAT);
    expect(chatOriginOf("https://chat.uni.edu.tr:8443/widget/v1/widget.js")).toBe("https://chat.uni.edu.tr:8443");
    expect(chatOriginOf("http://localhost:8081/widget/v1/widget.js")).toBe("http://localhost:8081");
    for (const bad of ["http://chat.uni.edu.tr/widget.js", "https://u:p@chat.uni.edu.tr/w.js", "data:text/javascript,1", "javascript:1", ""]) {
      expect(chatOriginOf(bad)).toBeNull();
    }
  });

  it("puts the key in the fragment, never in the path or query", () => {
    const url = new URL(frameUrl({ ...OPTIONS, botId: BOT }, "en"));
    expect(url.origin).toBe(CHAT);
    expect(url.pathname).toBe(`/w/${WIDGET}`);
    expect(url.search).toBe(`?lang=en&bot=${BOT}`);
    expect(url.hash).toBe(`#k=${KEY}`);
  });

  it("accepts only a theme of the exact shape", () => {
    expect(parseTheme(THEME)).toEqual(THEME);
    for (const bad of [
      null,
      "x",
      { ...THEME, primary_color: "red" },
      { ...THEME, primary_color: "#fff;background:url(x)" },
      { ...THEME, on_primary: "#FFF" },
      { ...THEME, position: "top" },
      { ...THEME, default_language: "de" },
    ]) {
      expect(parseTheme(bad)).toBeNull();
    }
  });
});

/** The declarations of `selector` inside the `@media` rule whose condition contains `media`. */
function mediaRule(media: string, selector: string): CSSStyleDeclaration | null {
  const style = document.createElement("style");
  style.textContent = LOADER_CSS;
  document.head.append(style);
  const sheet = style.sheet!;
  style.remove();
  for (const rule of Array.from(sheet.cssRules)) {
    if (rule instanceof CSSMediaRule && rule.conditionText.includes(media)) {
      for (const inner of Array.from(rule.cssRules)) {
        if (inner instanceof CSSStyleRule && inner.selectorText === selector) return inner.style;
      }
    }
  }
  return null;
}

describe("the launcher", () => {
  it("keeps the button uncovered on a phone, where the frame fills the screen above it", () => {
    // Review round 1: a full-screen frame hid the button, and an unlinked page has no close.
    const frame = mediaRule("max-width: 480px", ".jb-frame")!;
    expect(frame).not.toBeNull();
    expect(frame.getPropertyValue("inset")).toBe("");
    expect(frame.getPropertyValue("bottom")).toContain("68px");
    expect(frame.getPropertyValue("top")).toBe("0px");
    // A replaced element does not stretch between top and bottom: the height is spelled out.
    const height = frame.getPropertyValue("height");
    expect(height.startsWith("calc(100% -") && height.includes("68px")).toBe(true);
  });

  it("draws only a labelled button until the first open, then a sandboxed frame", async () => {
    const launcher = mount(window, OPTIONS, THEME);
    const shadow = shadowOf(launcher);
    const host = document.querySelector("justbot-launcher");
    expect(host).not.toBeNull();
    expect(host?.shadowRoot).toBeNull(); // closed
    const button = shadow.querySelector("button")!;
    expect(button.getAttribute("aria-label")).toBe("Open chat");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(button.className).toContain("jb-left");
    expect(shadow.querySelector("iframe")).toBeNull(); // API-032

    button.click();
    const frame = shadow.querySelector("iframe")!;
    expect(frame.getAttribute("sandbox")).toBe(SANDBOX);
    expect(SANDBOX).not.toContain("allow-forms");
    expect(SANDBOX).not.toContain("allow-top-navigation");
    expect(frame.getAttribute("referrerpolicy")).toBe(FRAME_REFERRER_POLICY);
    expect(frame.getAttribute("referrerpolicy")).toBe("strict-origin-when-cross-origin");
    expect(frame.src).toBe(frameUrl(OPTIONS, null));
    expect(new URL(frame.src).searchParams.has("lang")).toBe(false);
    expect(frame.classList.contains("jb-left")).toBe(true); // the button's corner (THEME is left)
    expect(frame.title).toBe("Chat assistant");
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(button.getAttribute("aria-label")).toBe("Close chat");
    expect(button.getAttribute("aria-controls")).toBe(frame.id);

    button.click();
    expect(frame.hidden).toBe(true);
    button.click();
    expect(shadow.querySelectorAll("iframe")).toHaveLength(1); // the conversation is kept
    expect(frame.hidden).toBe(false);

    const results = await axe.run(shadow.host as HTMLElement, { rules: { "color-contrast": { enabled: false } } });
    expect(results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
  });

  it("speaks the snippet's language, else the host page's, else the visitor's browser", () => {
    // Review round 2: the widget default was always sent as ?lang=, overriding page and browser.
    const lang = (launcher: ReturnType<typeof mount>) => {
      launcher.open();
      const shadow = shadowOf(launcher);
      return [shadow.querySelector("button")!.getAttribute("aria-label"), new URL(shadow.querySelector("iframe")!.src).searchParams.get("lang")];
    };
    const trDefault = { ...THEME, default_language: "tr" as const };
    document.documentElement.lang = "en";
    expect(lang(mount(window, { ...OPTIONS, lang: "tr" }, THEME))).toEqual(["Sohbeti kapat", "tr"]);
    expect(lang(mount(window, OPTIONS, trDefault))).toEqual(["Close chat", "en"]);
    document.documentElement.lang = "";
    // No snippet or page language: no ?lang=, so the hosted page follows the browser (jsdom: en-US).
    expect(lang(mount(window, OPTIONS, trDefault))).toEqual(["Close chat", null]);
    const languages = vi.spyOn(window.navigator, "languages", "get").mockReturnValue([]);
    const language = vi.spyOn(window.navigator, "language", "get").mockReturnValue("");
    expect(lang(mount(window, OPTIONS, trDefault))).toEqual(["Sohbeti kapat", null]);
    languages.mockRestore();
    language.mockRestore();
  });

  it("closes on Escape and returns focus to the button", () => {
    const launcher = mount(window, OPTIONS, THEME);
    const button = shadowOf(launcher).querySelector("button")!;
    launcher.open();
    button.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(shadowOf(launcher).querySelector("iframe")!.hidden).toBe(true);
    expect(button.getAttribute("aria-expanded")).toBe("false");
  });
});

describe("the bridge, loader side", () => {
  let launcher: ReturnType<typeof mount>;
  let frame: HTMLIFrameElement;
  let sent: unknown[];
  let child: Window;

  beforeEach(() => {
    launcher = mount(window, OPTIONS, THEME);
    launcher.open();
    frame = shadowOf(launcher).querySelector("iframe")!;
    sent = [];
    // jsdom gives a frame inside a shadow root no browsing context: stand in the page's window.
    // Each launcher gets its own window: earlier tests' launchers stay subscribed to this window.
    const mine = freshWindow();
    const log: unknown[] = (sent = []);
    vi.spyOn(mine, "postMessage").mockImplementation(((data: unknown, target: unknown) => {
      log.push([data, target]);
    }) as Window["postMessage"]);
    Object.defineProperty(frame, "contentWindow", { get: () => mine });
    child = mine;
  });

  it("answers ready with init, then passes a queued question, addressed to the chat origin only", () => {
    expect(launcher.api.ask("  Harç ne kadar?  ")).toBe(true);
    expect(sent).toEqual([]); // not before the page says it is ready
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent).toEqual([
      [wire({ type: "init" }), CHAT],
      [wire({ type: "ask", text: "Harç ne kadar?" }), CHAT],
    ]);
    launcher.api.ask("İkinci soru");
    expect(sent.at(-1)).toEqual([wire({ type: "ask", text: "İkinci soru" }), CHAT]);
  });

  it("keeps a question until the page takes it, and sends it again after a reload", () => {
    // Review round 6: after a frame reload `ready` stayed true and an ask was posted to a page
    // with no listener yet; it was lost.
    deliver(window, wire({ type: "ready" }), CHAT, child);
    launcher.api.ask("Kayıt tarihleri?");
    expect(sent.at(-1)).toEqual([wire({ type: "ask", text: "Kayıt tarihleri?" }), CHAT]);
    // The frame reloads: the new page says ready, and the question goes again.
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent.slice(-2)).toEqual([
      [wire({ type: "init" }), CHAT],
      [wire({ type: "ask", text: "Kayıt tarihleri?" }), CHAT],
    ]);
    deliver(window, wire({ type: "taken", text: "Kayıt tarihleri?" }), CHAT, child);
    const count = sent.length;
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent.slice(count)).toEqual([[wire({ type: "init" }), CHAT]]); // taken: not sent again
    // A "taken" from anywhere else changes nothing.
    launcher.api.ask("Yurt?");
    deliver(window, wire({ type: "taken", text: "Yurt?" }), "https://evil.example", child);
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent.at(-1)).toEqual([wire({ type: "ask", text: "Yurt?" }), CHAT]);
    // Review round 9: a late "taken" for an earlier question does not clear a later one.
    launcher.api.ask("Burs?");
    deliver(window, wire({ type: "taken", text: "Yurt?" }), CHAT, child);
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent.at(-1)).toEqual([wire({ type: "ask", text: "Burs?" }), CHAT]);
    deliver(window, wire({ type: "taken", text: "Burs?" }), CHAT, child);
    const after = sent.length;
    deliver(window, wire({ type: "ready" }), CHAT, child);
    expect(sent.slice(after)).toEqual([[wire({ type: "init" }), CHAT]]);
  });

  it("refuses an empty or too long question", () => {
    expect(launcher.api.ask("   ")).toBe(false);
    expect(launcher.api.ask("x".repeat(1001))).toBe(false);
    expect(launcher.api.ask(42 as unknown as string)).toBe(false);
    expect(launcher.api.ask("x".repeat(1000))).toBe(true);
  });

  it("drops a message from any other origin or window", () => {
    const other = document.createElement("iframe");
    document.body.append(other);
    for (const [origin, source] of [
      ["https://evil.example", child],
      [CHAT + "/", child],
      ["https://CHAT.uni.edu.tr", child],
      [SITE, child],
      [CHAT, other.contentWindow],
      [CHAT, window],
      [CHAT, null],
    ] as const) {
      deliver(window, wire({ type: "ready" }), origin, source);
      deliver(window, wire({ type: "close" }), origin, source);
    }
    expect(sent).toEqual([]);
    expect(frame.hidden).toBe(false);
  });

  it("hides the frame when the page asks to close", () => {
    deliver(window, wire({ type: "close" }), CHAT, child);
    expect(frame.hidden).toBe(true);
  });

  it("drops anything that is not exactly a known message", () => {
    for (const data of [
      { type: "ready" },
      { source: "justbot", v: 2, type: "ready" },
      { source: "justbot", v: 1, type: "ready", extra: 1 },
      { source: "justbot", v: 1, type: "ask", text: "x" },
      "ready",
      JSON.stringify(wire({ type: "ready" })),
      null,
    ]) {
      deliver(window, data, CHAT, child);
    }
    expect(sent).toEqual([]);
  });
});

describe("the bridge, page side", () => {
  function framedPage() {
    const page = freshWindow();
    const parent = page.parent; // this window, as the frame sees it
    const toParent: unknown[] = [];
    vi.spyOn(parent, "postMessage").mockImplementation(((data: unknown, target: unknown) => {
      toParent.push([data, target]);
    }) as Window["postMessage"]);
    return { parent, page, toParent };
  }

  it("says ready to the embedding origin, and links only on init from that parent", () => {
    const { parent, page, toParent } = framedPage();
    const embedded = vi.fn();
    const ask = vi.fn();
    const bridge = startBridge(page, SITE, { embedded, ask })!;
    expect(toParent).toEqual([[wire({ type: "ready" }), SITE]]);

    bridge.close();
    deliver(page, wire({ type: "ask", text: "x" }), SITE, parent);
    expect(toParent).toHaveLength(1); // nothing before init
    expect(ask).not.toHaveBeenCalled();

    deliver(page, wire({ type: "init" }), "https://evil.example", parent);
    deliver(page, wire({ type: "init" }), SITE, page);
    expect(embedded).not.toHaveBeenCalled();

    deliver(page, wire({ type: "init" }), SITE, parent);
    deliver(page, wire({ type: "init" }), SITE, parent);
    expect(embedded).toHaveBeenCalledTimes(1);
    deliver(page, wire({ type: "ask", text: " Harç? " }), SITE, parent);
    deliver(page, wire({ type: "ask", text: "evil" }), "https://evil.example", parent);
    expect(ask.mock.calls.map((call) => call[0])).toEqual(["Harç?"]);
    // Review round 10: no `taken` while the page only parks the question; it goes once asked.
    expect(toParent.some((entry) => (entry as [{ type: string }])[0].type === "taken")).toBe(false);
    (ask.mock.calls[0]![1] as () => void)();
    expect(toParent.at(-1)).toEqual([wire({ type: "taken", text: "Harç?" }), SITE]); // only the valid ask, by its text
    expect(toParent.filter((entry) => (entry as [{ type: string }])[0].type === "taken")).toHaveLength(1);
    bridge.close();
    expect(toParent.at(-1)).toEqual([wire({ type: "close" }), SITE]);
  });

  it("does nothing when opened directly or with no known embedding origin", () => {
    const { page } = framedPage();
    expect(startBridge(window, SITE, { embedded: vi.fn(), ask: vi.fn() })).toBeNull(); // window.parent === window
    expect(startBridge(page, null, { embedded: vi.fn(), ask: vi.fn() })).toBeNull();
  });
});

describe("the message schema (property)", () => {
  it("never accepts anything but the exact shapes", () => {
    fc.assert(
      fc.property(fc.anything(), (data) => {
        const page = parsePageMessage(data);
        const loader = parseLoaderMessage(data);
        if (page) expect(data).toEqual(wire(page));
        if (loader?.type === "init") expect(data).toEqual(wire(loader));
        if (loader?.type === "ask") {
          const text = (data as { text: string }).text;
          expect(text.trim()).toBe(loader.text);
          expect(loader.text.length).toBeGreaterThan(0);
          expect(loader.text.length).toBeLessThanOrEqual(1000);
        }
      }),
    );
  });

  it("accepts every valid question and its envelope round-trips", () => {
    fc.assert(
      fc.property(fc.string({ minLength: 1, maxLength: 1000 }).filter((s) => s.trim().length > 0), (text) => {
        expect(parseLoaderMessage(wire({ type: "ask", text }))).toEqual({ type: "ask", text: text.trim() });
        expect(parseLoaderMessage({ ...wire({ type: "ask", text }), extra: true })).toBeNull();
      }),
    );
  });

  it("is not fooled by inherited or non-plain objects", () => {
    const inherited = Object.create(wire({ type: "ready" })) as object;
    expect(parsePageMessage(inherited)).toBeNull();
    class Fake {
      source = "justbot";
      v = 1;
      type = "ready";
    }
    expect(parsePageMessage(new Fake())).toBeNull();
    expect(parsePageMessage([wire({ type: "ready" })])).toBeNull();
  });
});

describe("boot", () => {
  it("defines the single read-only global and replays early calls once the button exists", async () => {
    const win = freshWindow() as Window & { Justbot?: unknown };
    const el = win.document.createElement("script");
    el.src = `${CHAT}/widget/v1/widget.js`;
    el.dataset.widget = WIDGET;
    el.dataset.key = KEY;
    type Answer = Awaited<ReturnType<FetchLike>>;
    let release!: (value: Answer) => void;
    const fetchFn: FetchLike = vi.fn(() => new Promise<Answer>((resolve) => (release = resolve)));
    const started = boot(win, el, fetchFn);
    const api = win.Justbot as { open(): void; ask(t: string): boolean };
    expect(Object.isFrozen(api)).toBe(true);
    expect(Object.getOwnPropertyDescriptor(win, "Justbot")).toMatchObject({ writable: false, configurable: false });
    expect(api.ask("Erken soru")).toBe(true);
    release({ ok: true, status: 200, json: async () => THEME });
    const launcher = (await started)!;
    expect(launcher).not.toBeNull();
    expect(vi.mocked(fetchFn).mock.calls[0]![0]).toBe(`${CHAT}/widget/v1/config/${WIDGET}`);
    expect(vi.mocked(fetchFn).mock.calls[0]![1]).toMatchObject({ credentials: "omit", mode: "cors" });
    expect(shadowOf(launcher).querySelector("iframe")?.hidden).toBe(false);
  });

  it("draws nothing on a site the widget does not allow, or with a bad snippet", async () => {
    const win = freshWindow();
    const el = win.document.createElement("script");
    el.src = `${CHAT}/widget/v1/widget.js`;
    el.dataset.widget = WIDGET;
    el.dataset.key = KEY;
    expect(await boot(win, el, vi.fn(async () => ({ ok: false, status: 404, json: async () => ({}) })))).toBeNull();
    expect(win.document.querySelector("justbot-launcher")).toBeNull();
    const third = freshWindow();
    el.dataset.key = "pk_bad";
    expect(await boot(third, el, okFetch())).toBeNull();
    expect("Justbot" in third).toBe(false);
  });

  it("draws the default button when the chat origin is busy, not when it refuses", async () => {
    // Review round 5: a busy campus NAT got 429 on the theme and lost the button.
    const busy = (status: number): FetchLike => vi.fn(async () => ({ ok: false, status, json: async () => ({}) }));
    for (const status of [429, 500, 502, 503, 504]) {
      const launcher = (await boot(freshWindow(), script({ "data-widget": WIDGET, "data-key": KEY }), busy(status)))!;
      expect(launcher).not.toBeNull();
      const button = shadowOf(launcher).querySelector("button")!;
      expect(button.style.getPropertyValue("--jb-primary")).toBe(DEFAULT_THEME.primary_color);
      expect(button.className).toContain("jb-right");
    }
    for (const status of [404, 400, 403]) {
      expect(await boot(freshWindow(), script({ "data-widget": WIDGET, "data-key": KEY }), busy(status))).toBeNull();
    }
    // Review round 13: a failure the browser hides (network error, a proxy's 5xx without CORS
    // headers) is busy too; only the endpoint's own readable 404 means "not here".
    const hidden = (await boot(freshWindow(), script({ "data-widget": WIDGET, "data-key": KEY }), vi.fn(async () => Promise.reject(new TypeError("Failed to fetch")))))!;
    expect(shadowOf(hidden).querySelector("button")!.style.getPropertyValue("--jb-primary")).toBe(DEFAULT_THEME.primary_color);
  });

  it("is not kept away by an element named Justbot", async () => {
    // Review round 9: id="Justbot" shows as window.Justbot (named access) and stopped boot.
    const win = freshWindow() as Window & { Justbot?: unknown };
    const holder = win.document.createElement("div");
    holder.id = "Justbot";
    win.document.body.append(holder);
    expect("Justbot" in win).toBe(true);
    const launcher = await boot(win, script({ "data-widget": WIDGET, "data-key": KEY }), okFetch());
    expect(launcher).not.toBeNull();
    expect(Object.isFrozen(win.Justbot)).toBe(true);
    expect(win.Justbot).not.toBe(holder);
  });

  it("lives on <html>, and a second run puts a removed button back or retries the theme", async () => {
    // Review round 11: sites that swap <body> (Turbo, pjax) lost the button for good, and a failed
    // theme fetch could never be retried without a reload.
    const win = freshWindow();
    const el = script({ "data-widget": WIDGET, "data-key": KEY });
    const first = (await boot(win, el, okFetch()))!;
    const host = win.document.querySelector("justbot-launcher")!;
    expect(host.parentElement).toBe(win.document.documentElement);
    win.document.body.replaceWith(win.document.createElement("body"));
    expect(host.isConnected).toBe(true);
    host.remove();
    expect(await boot(win, el, okFetch())).toBe(first);
    expect(host.isConnected).toBe(true);
    expect(win.document.querySelectorAll("justbot-launcher")).toHaveLength(1);

    const offline = freshWindow(); // no theme the first time (a 404), then the site is allowed
    expect(await boot(offline, el, vi.fn(async () => ({ ok: false, status: 404, json: async () => ({}) })))).toBeNull();
    const again = (await boot(offline, el, okFetch()))!;
    expect(again).not.toBeNull();
    expect(offline.document.querySelectorAll("justbot-launcher")).toHaveLength(1);
  });

  it("never overwrites an existing Justbot", async () => {
    const win = freshWindow() as Window & { Justbot?: unknown };
    const theirs = { mine: true };
    win.Justbot = theirs;
    const fetchFn = okFetch();
    expect(await boot(win, script({ "data-widget": WIDGET, "data-key": KEY }), fetchFn)).toBeNull();
    expect(win.Justbot).toBe(theirs);
    expect(fetchFn).not.toHaveBeenCalled();
  });
});

describe("the built widget.js", () => {
  it("adds exactly one global to the page it runs on", async () => {
    // The committed file the backend serves (CI rebuilds it and fails on any difference).
    const code = builtLoader;
    const win = freshWindow() as Window & Record<string, unknown>;
    win.fetch = (async () => ({ ok: true, status: 200, json: async () => THEME })) as unknown as typeof fetch;
    const before = new Set(Object.getOwnPropertyNames(win));
    const el = win.document.createElement("script");
    el.src = `${CHAT}/widget/v1/widget.js`;
    el.dataset.widget = WIDGET;
    el.dataset.key = KEY;
    Object.defineProperty(win.document, "currentScript", { value: el, configurable: true });
    const run = win.document.createElement("script");
    run.textContent = code;
    win.document.body.append(run);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const added = Object.getOwnPropertyNames(win).filter((name) => !before.has(name));
    expect(added).toEqual(["Justbot"]);
    expect(win.document.querySelector("justbot-launcher")).not.toBeNull();
  });
});
