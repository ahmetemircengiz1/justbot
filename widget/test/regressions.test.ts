// Regressions from the code review of #97 (decision record 2026-12-15-barindirilan-sohbet-sayfasi).
import { afterEach, describe, expect, it, vi } from "vitest";
import type { StreamEvent, WidgetConfig } from "../src/api";
import { Api, ApiError } from "../src/api";
import { ChatApp } from "../src/app";
import { en, pickLanguage, tr } from "../src/i18n";
import { embeddingOrigin, originOf } from "../src/main";
import type { SessionKeeper } from "../src/session";
import { HumanCheckError, turnstile } from "../src/turnstile";

const BOT_A = "bot_" + "A".repeat(22);
const BOT_B = "bot_" + "B".repeat(22);
const CONFIG: WidgetConfig = {
  id: "wdg_" + "A".repeat(22),
  name: "W",
  theme: { primary_color: "#0b57d0", on_primary: "#ffffff", position: "right", default_language: "tr" },
  privacy_url: "",
  auto_routing: false,
  direct_access: false,
  languages: ["tr"],
  bots: [
    { id: BOT_A, name: "A", description: "", sample_questions: [], languages: ["tr"] },
    { id: BOT_B, name: "B", description: "", sample_questions: [], languages: ["tr"] },
  ],
  human_check: { mode: "invisible", site_key: "x" },
};
const META: StreamEvent = { name: "meta", data: { conversation_id: "cnv_" + "C".repeat(22), message_id: "m", bot: { id: "b", name: "x" } } };

/** An ask that waits for `release()` before sending its events. */
function gatedApi(events: StreamEvent[]) {
  let release = () => undefined as void;
  const bodies: Array<Record<string, unknown>> = [];
  const signals: AbortSignal[] = [];
  const ask = vi.fn(async (_t: string, body: Record<string, unknown>, onEvent: (e: StreamEvent) => void, signal: AbortSignal) => {
    bodies.push(body);
    signals.push(signal);
    if (bodies.length === 1) await new Promise<void>((resolve) => (release = resolve));
    for (const e of events) onEvent(e);
  });
  return { api: { ask } as unknown as Api, bodies, signals, release: () => release() };
}

function mount(api: Api, session: Partial<SessionKeeper> = { token: async () => "tok", drop: () => undefined }) {
  const root = document.createElement("div");
  document.body.replaceChildren(root);
  const app = new ChatApp({ doc: document, root, api, config: CONFIG, session: session as SessionKeeper, lang: "tr", botId: BOT_A });
  app.render();
  return { app, root };
}

function enter(el: HTMLElement): void {
  el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
}

afterEach(() => {
  vi.useRealTimers();
  delete window.turnstile;
});

describe("review fixes", () => {
  it("keeps the streaming answer and the typed text when Enter is pressed", async () => {
    const { api, signals, release, bodies } = gatedApi([{ name: "done", data: { usage: null, refusal: false, cached: false } }]);
    const { app, root } = mount(api);
    const running = app.ask("ilk");
    await vi.waitFor(() => expect(signals.length).toBe(1));
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    input.value = "ikinci";
    enter(input);
    expect(signals[0]?.aborted).toBe(false);
    expect(input.value).toBe("ikinci");
    expect(bodies.length).toBe(1);
    release();
    await running;
    (root.querySelector(".jb-send") as HTMLButtonElement).click(); // now Enter's twin: a send
    await vi.waitFor(() => expect(bodies.length).toBe(2));
  });

  it("stops the answer only with the Stop button", async () => {
    const { api, signals } = gatedApi([]);
    const { app, root } = mount(api);
    void app.ask("ilk");
    await vi.waitFor(() => expect(signals.length).toBe(1));
    (root.querySelector(".jb-send") as HTMLButtonElement).click();
    expect(signals[0]?.aborted).toBe(true);
  });

  it("does not carry a conversation over to a newly chosen bot", async () => {
    const { api, bodies, signals, release } = gatedApi([META]);
    const { app, root } = mount(api);
    const first = app.ask("ilk");
    await vi.waitFor(() => expect(signals.length).toBe(1));
    (root.querySelector(".jb-bot-line .jb-link") as HTMLElement).click();
    expect(signals[0]?.aborted).toBe(true);
    release(); // the old stream's meta arrives late
    await first;
    (Array.from(root.querySelectorAll(".jb-card")).find((c) => c.textContent?.startsWith("B")) as HTMLElement).click();
    await app.ask("ikinci");
    expect(bodies[1]).toMatchObject({ bot_id: BOT_B });
    expect(bodies[1]).not.toHaveProperty("conversation_id");
  });

  it("treats a stream cut before done as an error, not an answer", async () => {
    const stream = "event: meta\ndata: {\"conversation_id\":null,\"message_id\":\"m\",\"bot\":{\"id\":\"b\",\"name\":\"x\"}}\n\nevent: delta\ndata: {\"text\":\"Yar\"}\n\n";
    const fetcher = (async () => new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } })) as typeof fetch;
    const api = new Api("https://api.example", fetcher);
    const seen: string[] = [];
    await expect(api.ask("tok", { message: "x" }, (e) => seen.push(e.name), new AbortController().signal)).rejects.toMatchObject({
      code: "stream_incomplete",
    });
    expect(seen).toEqual(["meta", "delta"]);
    const { app, root } = mount(api);
    await app.ask("x");
    expect(root.querySelector(".jb-turn-status")?.textContent).toBe(tr.errorIncomplete);
    expect(root.querySelector(".jb-feedback")).toBeNull();
  });

  it("explains a refused embedding and a failed human check", async () => {
    const { api } = gatedApi([]);
    let error: Error = new ApiError(403, "origin_not_allowed");
    const { app, root } = mount(api, { token: async () => Promise.reject(error), drop: () => undefined });
    await app.ask("x");
    expect(root.querySelector(".jb-turn-status")?.textContent).toBe(tr.errorOrigin);
    error = new HumanCheckError("turnstile");
    await app.ask("y");
    const statuses = Array.from(root.querySelectorAll(".jb-turn-status")).map((s) => s.textContent);
    expect(statuses[1]).toBe(tr.errorHumanCheck);
  });
});

describe("the human check never hangs", () => {
  function fakeTurnstile() {
    const options: Array<Record<string, (token?: string) => void>> = [];
    const remove = vi.fn();
    window.turnstile = {
      render: (_el: HTMLElement, o: Record<string, unknown>) => {
        options.push(o as Record<string, (token?: string) => void>);
        return `w${options.length}`;
      },
      remove,
    };
    return { options, remove };
  }

  for (const name of ["timeout-callback", "expired-callback", "error-callback"]) {
    it(`fails on ${name}`, async () => {
      const { options, remove } = fakeTurnstile();
      const check = turnstile("site", "always", document.createElement("div"));
      await vi.waitFor(() => expect(options.length).toBe(1));
      options[0]?.[name]?.();
      await expect(check).rejects.toBeInstanceOf(HumanCheckError);
      expect(remove).toHaveBeenCalledWith("w1");
    });
  }

  it("fails when left open too long", async () => {
    vi.useFakeTimers();
    const { options } = fakeTurnstile();
    const check = turnstile("site", "always", document.createElement("div"));
    const caught = check.catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(0);
    expect(options.length).toBe(1);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(await caught).toBeInstanceOf(HumanCheckError);
  });

  it("passes the token on", async () => {
    const { options } = fakeTurnstile();
    const check = turnstile("site", "invisible", document.createElement("div"));
    await vi.waitFor(() => expect(options.length).toBe(1));
    expect(options[0]).toMatchObject({ action: "widget_session", appearance: "interaction-only" });
    options[0]?.callback?.("tok");
    await expect(check).resolves.toBe("tok");
  });
});

describe("review fixes, round 2", () => {
  it("stops at once while the session is still being opened", async () => {
    const asked = vi.fn();
    const api = { ask: asked } as unknown as Api;
    const pending = new Promise<string>(() => undefined); // a human check that never ends
    const { app, root } = mount(api, { token: () => pending, drop: () => undefined });
    const first = app.ask("ilk");
    (root.querySelector(".jb-send") as HTMLButtonElement).click();
    await first;
    expect(root.querySelector(".jb-turn-status")?.textContent).toBe(tr.interrupted);
    expect((root.querySelector(".jb-send") as HTMLButtonElement).textContent).toBe(tr.send);
    expect(asked).not.toHaveBeenCalled();
  });

  it("frees the page when the bot changes during the human check", async () => {
    const pending = new Promise<string>(() => undefined);
    let token: () => Promise<string> = () => pending;
    const { api, bodies } = gatedApi([]);
    const { app, root } = mount(api, { token: () => token(), drop: () => undefined });
    const first = app.ask("ilk");
    (root.querySelector(".jb-bot-line .jb-link") as HTMLElement).click();
    await first;
    token = async () => "tok";
    (Array.from(root.querySelectorAll(".jb-card")).find((c) => c.textContent?.startsWith("B")) as HTMLElement).click();
    const second = app.ask("ikinci");
    await vi.waitFor(() => expect(bodies).toEqual([expect.objectContaining({ message: "ikinci", bot_id: BOT_B })]));
    void second;
  });

  it("redraws the welcome in the chosen language", () => {
    const root = document.createElement("div");
    document.body.replaceChildren(root);
    const app = new ChatApp({
      doc: document, root, api: {} as Api, config: { ...CONFIG, privacy_url: "https://ytu.edu.tr/kvkk" },
      session: {} as SessionKeeper, lang: "tr", botId: null,
    });
    app.render();
    expect(root.textContent).toContain(tr.chooseBot);
    app.setLanguage("en");
    expect(root.textContent).toContain(en.chooseBot);
    expect(root.textContent).not.toContain(tr.chooseBot);
    expect(root.textContent).not.toContain(tr.privacyNote);
    expect(root.querySelectorAll(".jb-welcome").length).toBe(1);
  });

  it("sends only the origin of a referrer", () => {
    expect(originOf("https://ytu.edu.tr/arama?q=" + "x".repeat(5000))).toBe("https://ytu.edu.tr");
    expect(originOf("")).toBeNull();
    expect(originOf("not a url")).toBeNull();
    expect(originOf("data:text/html,x")).toBeNull();
  });
});

describe("review fixes, round 3", () => {
  it("offers no language the bots do not speak", () => {
    const root = document.createElement("div");
    document.body.replaceChildren(root);
    const only = (languages: string[]) => {
      const app = new ChatApp({ doc: document, root, api: {} as Api, config: { ...CONFIG, languages }, session: {} as SessionKeeper, lang: "tr", botId: BOT_A });
      app.render();
      (root.querySelector(".jb-menu-button") as HTMLElement).click();
      return Array.from(root.querySelectorAll(".jb-menu-item")).map((b) => b.textContent);
    };
    expect(only(["tr"])).not.toContain(tr.language);
    expect(only(["tr", "en"])).toContain(tr.language);
  });

  it("falls back only to an offered language", () => {
    expect(pickLanguage(null, ["de-DE"], "tr", ["en"])).toBe("en");
    expect(pickLanguage("tr", [], "en", ["en"])).toBe("en");
    expect(pickLanguage(null, [], "en", ["tr"])).toBe("tr");
    expect(pickLanguage(null, [], "en", [])).toBe("en");
  });

  it("drops a revoked session on a helper call and tries once more with a new one", async () => {
    const tokens = ["dead", "fresh"];
    const drop = vi.fn();
    const used: string[] = [];
    const api = {
      ask: async (_t: string, _b: unknown, onEvent: (e: StreamEvent) => void) => {
        onEvent({ name: "meta", data: { conversation_id: null, message_id: "msg_" + "M".repeat(22), bot: { id: "b", name: "x" } } });
        onEvent({ name: "delta", data: { text: "ok" } });
        onEvent({ name: "done", data: { usage: null, refusal: false, cached: false } });
      },
      feedback: async (token: string) => {
        used.push(token);
        if (token === "dead") throw new ApiError(401, "unauthorized");
      },
    } as unknown as Api;
    let current = 0;
    const session = { token: async () => tokens[current] as string, drop: () => { drop(); current = 1; } };
    const { app, root } = mount(api, session);
    await app.ask("x");
    (root.querySelector(".jb-thumb") as HTMLElement).click();
    await vi.waitFor(() => expect(root.querySelector(".jb-thanks")?.textContent).toBe(tr.feedbackThanks));
    expect(used).toEqual(["dead", "fresh"]);
    expect(drop).toHaveBeenCalledTimes(1);
  });
});

describe("review fixes, round 4", () => {
  const ANSWER: StreamEvent[] = [
    { name: "meta", data: { conversation_id: null, message_id: "msg_" + "M".repeat(22), bot: { id: "b", name: "x" } } },
    { name: "delta", data: { text: "Ücret 1500 TL [S1]." } },
    { name: "citations", data: [{ id: "S1", citation_id: "c.1", n: 1, title: "Yönerge", article_no: null, page: null, date: null, url: null, snippet: null }] },
    { name: "done", data: { usage: null, refusal: false, cached: false } },
  ];

  it("asks once more with a new session when the old one is refused", async () => {
    const used: string[] = [];
    const api = {
      ask: async (token: string, _b: unknown, onEvent: (e: StreamEvent) => void) => {
        used.push(token);
        if (token === "dead") throw new ApiError(401, "unauthorized");
        for (const e of ANSWER) onEvent(e);
      },
    } as unknown as Api;
    let current = "dead";
    const drop = vi.fn(() => (current = "fresh"));
    const { app, root } = mount(api, { token: async () => current, drop });
    await app.ask("soru");
    expect(used).toEqual(["dead", "fresh"]);
    expect(drop).toHaveBeenCalledTimes(1);
    expect(root.querySelector(".jb-answer")?.textContent).toContain("1500 TL");
  });

  it("gives an unsent question back to the input", async () => {
    const api = { ask: async () => Promise.reject(new ApiError(503, "service_degraded")) } as unknown as Api;
    const { app, root } = mount(api);
    (root.querySelector(".jb-input") as HTMLTextAreaElement).value = "geri gelsin";
    await app.ask("geri gelsin");
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).value).toBe("geri gelsin");
  });

  it("is busy while it streams and keeps the keyboard on a badge through a redraw", async () => {
    let busyDuring: string | null = null;
    let focusAfter = "";
    const api = {
      ask: async (_t: string, _b: unknown, onEvent: (e: StreamEvent) => void, signal: AbortSignal) => {
        for (const e of ANSWER.slice(0, 3)) onEvent(e);
        busyDuring = document.querySelector(".jb-turn.jb-bot")?.getAttribute("aria-busy") ?? null;
        (document.querySelector(".jb-badge") as HTMLElement).focus();
        onEvent(ANSWER[2] as StreamEvent); // a redraw with the badge focused
        focusAfter = (document.activeElement as HTMLElement).className;
        onEvent(ANSWER[3] as StreamEvent);
        void signal;
      },
    } as unknown as Api;
    const { app, root } = mount(api);
    await app.ask("x");
    expect(busyDuring).toBe("true");
    expect(focusAfter).toBe("jb-badge");
    expect(root.querySelector(".jb-turn.jb-bot")?.getAttribute("aria-busy")).toBe("false");
  });
});

describe("review fixes, round 5", () => {
  it("lets the newly chosen bot be asked at once, and keeps the old question out of its input", async () => {
    let failOld: (e: unknown) => void = () => undefined;
    let finishNew: () => void = () => undefined;
    const bodies: Array<Record<string, unknown>> = [];
    const api = {
      ask: (_t: string, body: Record<string, unknown>) => {
        bodies.push(body);
        if (bodies.length === 1) return new Promise<void>((_r, reject) => (failOld = reject));
        return new Promise<void>((resolve) => (finishNew = resolve));
      },
    } as unknown as Api;
    const { app, root } = mount(api);
    const old = app.ask("eski soru");
    await vi.waitFor(() => expect(bodies.length).toBe(1));
    (root.querySelector(".jb-bot-line .jb-link") as HTMLElement).click();
    (Array.from(root.querySelectorAll(".jb-card")).find((c) => c.textContent?.startsWith("B")) as HTMLElement).click();
    expect((root.querySelector(".jb-send") as HTMLButtonElement).textContent).toBe(tr.send);
    const fresh = app.ask("yeni soru");
    await vi.waitFor(() => expect(bodies.length).toBe(2));
    expect(bodies[1]).toMatchObject({ message: "yeni soru", bot_id: BOT_B });
    failOld(new ApiError(503, "service_degraded"));
    await old;
    // The old question's end leaves the running one alone: still stoppable.
    expect((root.querySelector(".jb-send") as HTMLButtonElement).textContent).toBe(tr.stop);
    finishNew();
    await fresh.catch(() => undefined);
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).value).toBe("");
  });
});

describe("review fixes, round 6", () => {
  it("clears the used-up notice when the allowance renews, and leaves other notices alone", () => {
    const { app, root } = mount({} as Api);
    const status = () => root.querySelector(".jb-status")?.textContent;
    app.setUsage({ remaining: 0, resets_at: null });
    expect(status()).toBe(tr.exhaustedSoon);
    app.setUsage({ remaining: 10, resets_at: null });
    expect(status()).toBe("");
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).disabled).toBe(false);
    (root.querySelector(".jb-status") as HTMLElement).textContent = tr.deleted;
    app.setUsage({ remaining: 9, resets_at: null });
    expect(status()).toBe(tr.deleted);
  });

  it("takes a masked parent ('null') for no origin", () => {
    const framed = { top: {}, location: { ancestorOrigins: ["null"] }, document: { referrer: "" } } as unknown as Window;
    expect(embeddingOrigin(framed)).toBeNull();
  });

  it("removes a check whose callback ran inside render", async () => {
    const remove = vi.fn();
    window.turnstile = {
      render: (_el: HTMLElement, o: Record<string, unknown>) => {
        (o["unsupported-callback"] as () => void)();
        return "w1";
      },
      remove,
    };
    await expect(turnstile("site", "always", document.createElement("div"))).rejects.toBeInstanceOf(HumanCheckError);
    expect(remove).toHaveBeenCalledWith("w1");
  });
});

describe("review fixes, round 7", () => {
  it("unlocks a used-up page at its reset time", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-15T13:50:00Z"));
    const { app, root } = mount({} as Api);
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    app.setUsage({ remaining: 0, resets_at: "2026-12-15T14:00:00Z" });
    expect(input.disabled).toBe(true);
    await vi.advanceTimersByTimeAsync(9 * 60_000);
    expect(input.disabled).toBe(true);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(input.disabled).toBe(false);
    expect(root.querySelector(".jb-status")?.textContent).toBe("");
  });

  it("tries again after a minute when the reset time is unknown", async () => {
    vi.useFakeTimers();
    const { app, root } = mount({} as Api);
    app.setUsage({ remaining: 0, resets_at: null });
    await vi.advanceTimersByTimeAsync(60_000);
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).disabled).toBe(false);
  });

  it("gives back a question refused inside the stream", async () => {
    const api = {
      ask: async (_t: string, _b: unknown, onEvent: (e: StreamEvent) => void) => {
        onEvent({ name: "error", data: { code: "conversation_busy", status: 409 } });
      },
    } as unknown as Api;
    const { app, root } = mount(api);
    (root.querySelector(".jb-input") as HTMLTextAreaElement).value = "tekrar sorulacak";
    await app.ask("tekrar sorulacak");
    expect(root.querySelector(".jb-turn-status")?.textContent).toBe(tr.errorBusy);
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).value).toBe("tekrar sorulacak");
  });

  it("keeps an answered question out of the input", async () => {
    const api = {
      ask: async (_t: string, _b: unknown, onEvent: (e: StreamEvent) => void) => {
        onEvent({ name: "delta", data: { text: "Kısmi" } });
        onEvent({ name: "error", data: { code: "internal", status: 500 } });
      },
    } as unknown as Api;
    const { app, root } = mount(api);
    await app.ask("cevaplandı");
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).value).toBe("");
  });
});

describe("review fixes, round 9", () => {
  it("keeps a typed draft when a sample question is asked", async () => {
    const asked: Array<Record<string, unknown>> = [];
    const api = { ask: async (_t: string, body: Record<string, unknown>) => void asked.push(body) } as unknown as Api;
    const root = document.createElement("div");
    document.body.replaceChildren(root);
    const config = { ...CONFIG, bots: [{ ...CONFIG.bots[0]!, sample_questions: ["Harç ne kadar?"] }] };
    const app = new ChatApp({ doc: document, root, api, config, session: { token: async () => "t", drop: () => undefined } as unknown as SessionKeeper, lang: "tr", botId: null });
    app.render();
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    input.value = "yarım kalmış uzun soru";
    (root.querySelector(".jb-chip") as HTMLElement).click();
    await vi.waitFor(() => expect(asked).toEqual([expect.objectContaining({ message: "Harç ne kadar?" })]));
    expect(input.value).toBe("yarım kalmış uzun soru");
  });

  it("asks for a bot first instead of dropping a question on the card screen", async () => {
    const asked = vi.fn();
    const root = document.createElement("div");
    document.body.replaceChildren(root);
    const app = new ChatApp({ doc: document, root, api: { ask: asked } as unknown as Api, config: CONFIG, session: {} as SessionKeeper, lang: "tr", botId: null });
    app.render();
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    input.value = "Harç ne kadar?";
    await app.ask(input.value);
    expect(asked).not.toHaveBeenCalled();
    expect(root.querySelector(".jb-status")?.textContent).toBe(tr.chooseBotFirst);
    expect(input.value).toBe("Harç ne kadar?");
    expect(document.activeElement?.classList.contains("jb-card")).toBe(true);
  });

  it("closes the input when the widget has no bot to answer", () => {
    const root = document.createElement("div");
    document.body.replaceChildren(root);
    const app = new ChatApp({ doc: document, root, api: {} as Api, config: { ...CONFIG, bots: [] }, session: {} as SessionKeeper, lang: "tr", botId: null });
    app.render();
    expect((root.querySelector(".jb-input") as HTMLTextAreaElement).disabled).toBe(true);
    expect((root.querySelector(".jb-send") as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("review fixes, round 10", () => {
  const CITE = { id: "S1", citation_id: "msg_x.1", n: 1, title: "Yönerge", article_no: null, page: null, date: null, url: null, snippet: "alıntı" };

  async function openDuringStream(after: (emit: (e: StreamEvent) => void, root: HTMLElement) => Promise<void>) {
    let emit: (e: StreamEvent) => void = () => undefined;
    let finish = () => undefined as void;
    const api = {
      ask: (_t: string, _b: unknown, onEvent: (e: StreamEvent) => void) => {
        emit = onEvent;
        onEvent({ name: "delta", data: { text: "Ücret [S1]" } });
        onEvent({ name: "citations", data: [CITE] });
        return new Promise<void>((resolve) => (finish = resolve));
      },
      source: async () => ({ ...CITE, id: CITE.citation_id }),
    } as unknown as Api;
    const { app, root } = mount(api);
    const asking = app.ask("x");
    await vi.waitFor(() => expect(root.querySelector(".jb-badge")).not.toBeNull());
    await after(emit, root);
    finish();
    await asking;
  }

  it("returns focus to the redrawn badge after a streaming redraw", async () => {
    await openDuringStream(async (emit, root) => {
      const badge = root.querySelector(".jb-badge") as HTMLButtonElement;
      badge.focus();
      badge.click();
      await vi.waitFor(() => expect((root.querySelector(".jb-panel") as HTMLElement).hidden).toBe(false));
      emit({ name: "delta", data: { text: " ve dahası" } }); // the badge is rebuilt
      expect(badge.isConnected).toBe(false);
      (root.querySelector(".jb-close") as HTMLButtonElement).click();
      expect(document.activeElement).toBe(root.querySelector(".jb-answer .jb-badge"));
    });
  });

  it("returns focus to the redrawn source card the same way", async () => {
    await openDuringStream(async (emit, root) => {
      const card = root.querySelector(".jb-source") as HTMLButtonElement;
      card.focus();
      card.click();
      await vi.waitFor(() => expect((root.querySelector(".jb-panel") as HTMLElement).hidden).toBe(false));
      emit({ name: "delta", data: { text: "." } });
      (root.querySelector(".jb-close") as HTMLButtonElement).click();
      expect(document.activeElement).toBe(root.querySelector(".jb-source"));
    });
  });

  it("falls back to the input when the opener is gone for good", async () => {
    await openDuringStream(async (emit, root) => {
      (root.querySelector(".jb-badge") as HTMLButtonElement).focus();
      (root.querySelector(".jb-badge") as HTMLButtonElement).click();
      await vi.waitFor(() => expect((root.querySelector(".jb-panel") as HTMLElement).hidden).toBe(false));
      emit({ name: "replace", data: { text: "Kaynaksız düzeltme", reason: "grounding", refusal: null } });
      emit({ name: "citations", data: [] });
      (root.querySelector(".jb-close") as HTMLButtonElement).click();
      expect(document.activeElement).toBe(root.querySelector(".jb-input"));
    });
  });
});

describe("review fixes, round 12", () => {
  it("works without forms, as the SEC-103 sandbox (no allow-forms) requires", async () => {
    const asked: Array<Record<string, unknown>> = [];
    const api = {
      ask: async (_t: string, body: Record<string, unknown>, onEvent: (e: StreamEvent) => void) => {
        asked.push(body);
        onEvent({ name: "meta", data: { conversation_id: null, message_id: "msg_" + "M".repeat(22), bot: { id: "b", name: "x" } } });
        onEvent({ name: "delta", data: { text: "Cevap" } });
        onEvent({ name: "done", data: { usage: null, refusal: false, cached: false } });
      },
      feedback: vi.fn(async () => undefined),
    } as unknown as Api;
    const { root } = mount(api);
    // A sandbox without allow-forms blocks submission: any submit event is a failure here.
    const submitted = vi.fn();
    root.addEventListener("submit", submitted, true);
    const input = root.querySelector(".jb-input") as HTMLTextAreaElement;
    input.value = "Enter ile";
    enter(input);
    await vi.waitFor(() => expect(asked.length).toBe(1));
    input.value = "Düğme ile";
    (root.querySelector(".jb-send") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(asked.length).toBe(2));
    (root.querySelectorAll(".jb-thumb")[1] as HTMLElement).click();
    expect(root.querySelectorAll("form").length).toBe(0); // the reasons, too
    (root.querySelector(".jb-reasons .jb-send") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(root.querySelector(".jb-thanks")).not.toBeNull());
    expect(root.querySelectorAll("form").length).toBe(0);
    expect(submitted).not.toHaveBeenCalled();
  });
});
