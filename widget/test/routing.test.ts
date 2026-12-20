// covers: RAG-111, RAG-112, RAG-114, API-050
import axe from "axe-core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, StreamEvent, WidgetConfig } from "../src/api";
import { ApiError } from "../src/api";
import { ChatApp } from "../src/app";
import { format, tr } from "../src/i18n";
import type { SessionKeeper } from "../src/session";

const HOUSING = { id: "bot_" + "A".repeat(22), name: "Yurt" };
const ERASMUS = { id: "bot_" + "B".repeat(22), name: "Erasmus" };
const UNKNOWN = { id: "bot_" + "Z".repeat(22), name: "Başka" };
const CONVERSATION = "cnv_" + "C".repeat(22);

function config(autoRouting: boolean): WidgetConfig {
  return {
    id: "wdg_" + "A".repeat(22),
    name: "Asistan",
    theme: { primary_color: "#0b57d0", on_primary: "#ffffff", position: "right", default_language: "tr" },
    privacy_url: "",
    auto_routing: autoRouting,
    direct_access: false,
    languages: ["tr", "en"],
    bots: [HOUSING, ERASMUS].map((b) => ({ ...b, description: "", sample_questions: [], languages: ["tr"] })),
    human_check: { mode: "invisible", site_key: "x" },
  };
}

const meta = (bot: typeof HOUSING | null): StreamEvent => ({
  name: "meta",
  data: { conversation_id: bot ? CONVERSATION : null, message_id: "msg_" + "M".repeat(22), bot },
});
const done = (refusal = false): StreamEvent => ({ name: "done", data: { usage: null, refusal, cached: false } });
const delta: StreamEvent = { name: "delta", data: { text: "Cevap." } };
const refusal: StreamEvent = {
  name: "replace",
  data: {
    text: "Bulamadım",
    reason: "low_relevance",
    refusal: { message: "Bulamadım", contact_heading: null, contact_info: null, suggestions_heading: null, suggestions: [] },
  },
};
const answered = (bot: typeof HOUSING): StreamEvent[] => [meta(bot), delta, done()];

function mount(answers: (StreamEvent[] | Error)[], { autoRouting = true, botId = null as string | null } = {}) {
  const root = document.createElement("div");
  document.body.replaceChildren(root);
  const bodies: Record<string, unknown>[] = [];
  const ask = vi.fn(async (_token: string, body: Record<string, unknown>, onEvent: (e: StreamEvent) => void) => {
    bodies.push({ ...body });
    const next = answers.shift() ?? [];
    if (next instanceof Error) throw next;
    for (const event of next) onEvent(event);
  });
  const session = { token: async () => "tok", drop: vi.fn() } as unknown as SessionKeeper;
  const app = new ChatApp({ doc: document, root, api: { ask } as unknown as Api, config: config(autoRouting), session, lang: "tr", botId });
  app.render();
  const button = (name: string) =>
    Array.from(root.querySelectorAll<HTMLButtonElement>(".jb-log button")).find((b) => b.textContent === name) as HTMLButtonElement;
  return { app, root, bodies, button };
}

beforeEach(() => document.body.replaceChildren());

describe("routing among the widget's bots", () => {
  it("asks without a bot, then shows who answers and stays with it", async () => {
    const routed: StreamEvent = { name: "routed", data: { bot: ERASMUS, confidence: 0.9, alternatives: [HOUSING] } };
    const { app, root, bodies } = mount([[meta(ERASMUS), routed, delta, done()], answered(ERASMUS)]);
    expect(root.textContent).toContain(tr.routeHint);
    await app.ask("Hibe ne zaman?");
    expect(bodies[0]).not.toHaveProperty("bot_id");
    expect(root.querySelector(".jb-routed")?.textContent).toBe(`Erasmus ${tr.answering}`);
    expect(root.querySelector("header")?.textContent ?? root.textContent).toContain(`Erasmus ${tr.answering}`);
    await app.ask("Peki sonra?");
    expect(bodies[1]).toMatchObject({ bot_id: ERASMUS.id, conversation_id: CONVERSATION });
  });

  it("offers the candidates and asks the chosen one the same question once", async () => {
    const choose: StreamEvent = { name: "choose_bot", data: { candidates: [ERASMUS, HOUSING, UNKNOWN] } };
    const { app, root, bodies, button } = mount([[meta(null), choose, done()], answered(HOUSING)]);
    await app.ask("Başvuru?");
    expect(Array.from(root.querySelectorAll(".jb-choose button")).map((b) => b.textContent)).toEqual(["Erasmus", "Yurt"]);
    expect(root.querySelector(".jb-feedback")).toBeNull(); // nothing was answered
    expect((await axe.run(root, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
    button("Yurt").click();
    await vi.waitFor(() => expect(root.querySelector(".jb-answer")?.textContent).toContain("Cevap."));
    expect(bodies[1]).toMatchObject({ message: "Başvuru?", bot_id: HOUSING.id });
    expect(bodies[1]).not.toHaveProperty("conversation_id");
    expect(root.querySelectorAll(".jb-user").length).toBe(1); // the question is not shown twice
    expect(root.querySelector(".jb-choose")).toBeNull();
  });

  it("shows the list under a refusal when no bot covers the question", async () => {
    const choose: StreamEvent = { name: "choose_bot", data: { candidates: [HOUSING, ERASMUS] } };
    const { app, root } = mount([[meta(null), refusal, choose, done(true)]]);
    await app.ask("Hava nasıl?");
    expect(root.querySelector(".jb-refusal")?.textContent).toContain("Bulamadım");
    expect(root.querySelectorAll(".jb-choose button").length).toBe(2);
  });

  it("only offers a better bot, and starts a conversation of its own with it", async () => {
    const suggest: StreamEvent = { name: "suggest_switch", data: { bot: ERASMUS, question: null } };
    const { app, root, bodies, button } = mount([[meta(HOUSING), delta, suggest, done()], answered(HOUSING), answered(ERASMUS)], { botId: HOUSING.id });
    await app.ask("Hibe?");
    expect(root.querySelector(".jb-answer")?.textContent).toContain("Cevap.");
    expect(root.textContent).toContain(format(tr.suggestSwitch, { bot: "Erasmus" }));
    await app.ask("Yurt?"); // the suggestion was not taken: the same bot goes on
    expect(bodies[1]).toMatchObject({ bot_id: HOUSING.id, conversation_id: CONVERSATION });
    button(tr.switchBot).click();
    await vi.waitFor(() => expect(bodies).toHaveLength(3));
    expect(bodies[2]).toMatchObject({ message: "Hibe?", bot_id: ERASMUS.id });
    expect(bodies[2]).not.toHaveProperty("conversation_id");
  });

  it("puts the suggestion in place of a refusal", async () => {
    const suggest: StreamEvent = { name: "suggest_switch", data: { bot: ERASMUS, question: null } };
    const { app, root } = mount([[meta(HOUSING), refusal, suggest, done(true)]], { botId: HOUSING.id });
    await app.ask("Hibe?");
    expect(root.querySelector(".jb-refusal")).toBeNull();
    expect(root.querySelector(".jb-switch")).not.toBeNull();
  });

  it("asks the other bot a follow-up as it reads on its own", async () => {
    const suggest: StreamEvent = { name: "suggest_switch", data: { bot: ERASMUS, question: "Erasmus başvurusu ne zaman?" } };
    const { app, bodies, button } = mount([[meta(HOUSING), refusal, suggest, done(true)], answered(ERASMUS)], { botId: HOUSING.id });
    await app.ask("Peki başvurusu?");
    button(tr.switchBot).click();
    await vi.waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]).toMatchObject({ message: "Erasmus başvurusu ne zaman?", bot_id: ERASMUS.id });
  });

  it("closes an unanswered choice when another question is asked", async () => {
    const choose: StreamEvent = { name: "choose_bot", data: { candidates: [HOUSING, ERASMUS] } };
    const { app, root, bodies, button } = mount([[meta(null), choose, done()], answered(HOUSING)]);
    await app.ask("Başvuru?");
    await app.ask("Yurt ücreti?");
    expect(button("Erasmus").disabled).toBe(true);
    button("Erasmus").click();
    expect(bodies).toHaveLength(2);
    expect(root.querySelector(".jb-answer")).not.toBeNull();
  });

  it("keeps the choice open when the next question fails", async () => {
    const choose: StreamEvent = { name: "choose_bot", data: { candidates: [HOUSING, ERASMUS] } };
    const busy: StreamEvent = { name: "error", data: { code: "conversation_busy", status: 409 } };
    const { app, bodies, button } = mount([[meta(null), choose, done()], [busy], answered(ERASMUS)]);
    await app.ask("Hibe?");
    await app.ask("Yurt ücreti?");
    expect(button("Erasmus").disabled).toBe(false);
    button("Erasmus").click();
    await vi.waitFor(() => expect(bodies).toHaveLength(3));
    expect(bodies[2]).toMatchObject({ message: "Hibe?", bot_id: ERASMUS.id });
  });

  it("names the bot that answers when only one was left to", async () => {
    const { app, root, bodies } = mount([answered(ERASMUS), answered(ERASMUS)]);
    await app.ask("Hibe?");
    expect(root.textContent).toContain(`Erasmus ${tr.answering}`);
    await app.ask("Sonra?");
    expect(bodies[1]).toMatchObject({ bot_id: ERASMUS.id });
  });

  it("ignores a bot that is not on the widget", async () => {
    const { app, root } = mount([[meta(HOUSING), delta, { name: "suggest_switch", data: { bot: UNKNOWN, question: null } }, done()]], { botId: HOUSING.id });
    await app.ask("Hibe?");
    expect(root.querySelector(".jb-switch")).toBeNull();
  });

  it("asks for a choice first when routing is off", async () => {
    const { app, root, bodies } = mount([], { autoRouting: false });
    await app.ask("Hibe?");
    expect(bodies).toEqual([]);
    expect(root.textContent).toContain(tr.chooseBotFirst);
    expect(root.textContent).not.toContain(tr.routeHint);
  });

  it("offers every bot when routing was turned off after the page loaded", async () => {
    const { app, root } = mount([new ApiError(400, "invalid_request")]);
    await app.ask("Hibe?");
    expect(root.querySelectorAll(".jb-choose button").length).toBe(2);
  });

  it("asks a host page's question at once when the server can route it", async () => {
    const { app, bodies } = mount([answered(HOUSING)]);
    const taken = vi.fn();
    app.askFromHost("Yurt?", taken);
    await vi.waitFor(() => expect(bodies).toHaveLength(1));
    expect(taken).toHaveBeenCalledTimes(1);
  });
});
