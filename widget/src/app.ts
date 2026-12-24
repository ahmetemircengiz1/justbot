// The hosted chat page (Spec 05 sections 5.2-5.3). Text from the server is written with
// textContent; an answer goes through lib/safeHtml.ts alone (SEC-026).

import type { Api, BotCard, BotRef, Citation, Refusal, StreamEvent, Usage, WidgetConfig } from "./api";
import { ApiError } from "./api";
import { format, messages, type Lang, type Messages } from "./i18n";
import { renderAnswer, safeUrl } from "./lib/safeHtml";
import type { SessionKeeper } from "./session";
import { HumanCheckError } from "./turnstile";

const MAX_CHARS = 1000;
const COUNTER_FROM = 900;
const LOW_ALLOWANCE = 3;
const UNLOCK_MIN_MS = 5_000;
const UNLOCK_MAX_MS = 24 * 60 * 60_000;
const UNLOCK_UNKNOWN_MS = 60_000;
const REASONS = ["wrong", "incomplete", "irrelevant", "outdated", "other"] as const;

/** `work`, or a rejection as soon as `signal` aborts (the work itself goes on unobserved). */
function untilAborted<T>(work: Promise<T>, signal: AbortSignal): Promise<T> {
  if (signal.aborted) return Promise.reject(new DOMException("aborted", "AbortError"));
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new DOMException("aborted", "AbortError"));
    signal.addEventListener("abort", onAbort, { once: true });
    work.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

export interface AppDeps {
  doc: Document;
  root: HTMLElement;
  api: Api;
  config: WidgetConfig;
  session: SessionKeeper;
  lang: Lang;
  botId: string | null;
}

interface Turn {
  el: HTMLElement;
  body: HTMLElement;
  status: HTMLElement;
  question: string; // as asked, for asking another bot
  asked: HTMLElement; // the bubble showing it
  text: string;
  citations: Citation[];
  messageId: string | null;
  refused: boolean;
  degraded: boolean;
}

export class ChatApp {
  private readonly doc: Document;
  private t: Messages;
  private lang: Lang;
  private bot: BotCard | null;
  private conversationId: string | null = null;
  private running: AbortController | null = null;
  private piiNoticeShown = false;
  private usage: Usage | null = null;
  private usageText: string | null = null;
  private unlockTimer: ReturnType<typeof setTimeout> | null = null;
  /** Set when widget.js frames the page: its close button and what it does. */
  private frameClose: { button: HTMLButtonElement; close: () => void } | null = null;
  /** A Justbot.ask question waiting for the running answer to end or an assistant to be chosen. */
  private hostQuestion: { text: string; taken: () => void } | null = null;

  private readonly el: {
    header: HTMLElement;
    title: HTMLElement;
    botLine: HTMLElement;
    menuButton: HTMLButtonElement;
    menu: HTMLElement;
    log: HTMLElement;
    status: HTMLElement;
    form: HTMLElement;
    input: HTMLTextAreaElement;
    counter: HTMLElement;
    send: HTMLButtonElement;
    panel: HTMLElement;
    check: HTMLElement;
  };

  constructor(private readonly deps: AppDeps) {
    this.doc = deps.doc;
    this.lang = deps.lang;
    this.t = messages(deps.lang);
    const bots = deps.config.bots;
    this.bot = bots.find((b) => b.id === deps.botId) ?? (bots.length === 1 ? (bots[0] ?? null) : null);
    this.el = this.build();
  }

  /** widget.js frames the page (bridge/page.ts): a close button that hides the frame, and Esc
   * does the same when no panel or menu is open. */
  setEmbedded(close: () => void): void {
    if (this.frameClose) return;
    const button = this.make("button", "jb-frame-close", "×");
    button.type = "button";
    button.setAttribute("aria-label", this.t.closeChat);
    button.addEventListener("click", () => close());
    this.el.header.append(button);
    this.el.header.classList.add("jb-framed");
    this.frameClose = { button, close };
  }

  /** A question the host page passed with Justbot.ask(text). It never touches the box (a typed
   * draft stays): while an answer runs, or before an assistant is chosen, it waits, and it is
   * asked as soon as the page is free. Only the latest one waits. `taken` is called when it is
   * really asked, so the loader can send a waiting one again after a reload. */
  askFromHost(text: string, taken: () => void = () => undefined): void {
    this.hostQuestion = { text, taken };
    if (!this.bot && !this.routes && !this.running) void this.ask(text, false); // says "choose an assistant first"
    this.flushHostQuestion();
  }

  private flushHostQuestion(): void {
    if (this.hostQuestion === null || this.running || (!this.bot && !this.routes)) return;
    const { text, taken } = this.hostQuestion;
    this.hostQuestion = null;
    taken(); // from here a failure gives it back into the box, not to the loader
    void this.ask(text, false, true);
  }

  /** A question may be asked without choosing: the server finds the bot (RAG-111, RAG-114). */
  private get routes(): boolean {
    return this.deps.config.auto_routing && this.deps.config.bots.length > 1;
  }

  get checkHost(): HTMLElement {
    return this.el.check;
  }

  // --- layout ---------------------------------------------------------------------------------

  private make<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
    const el = this.doc.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  private build(): ChatApp["el"] {
    const { root, config } = this.deps;
    root.replaceChildren();
    root.className = "jb";
    root.style.setProperty("--jb-primary", config.theme.primary_color);
    root.style.setProperty("--jb-on-primary", config.theme.on_primary);

    const header = this.make("header", "jb-header");
    const title = this.make("h1", "jb-title", config.name);
    const botLine = this.make("p", "jb-bot-line");
    const menuButton = this.make("button", "jb-menu-button");
    menuButton.type = "button";
    menuButton.setAttribute("aria-haspopup", "true");
    menuButton.setAttribute("aria-expanded", "false");
    menuButton.textContent = "⋮";
    const menu = this.make("div", "jb-menu");
    menu.hidden = true;
    menu.id = "jb-menu";
    menuButton.setAttribute("aria-controls", menu.id);
    header.append(title, botLine, menuButton);

    const log = this.make("main", "jb-log");
    log.setAttribute("aria-live", "polite");
    log.setAttribute("aria-relevant", "additions");
    const status = this.make("p", "jb-status");
    status.setAttribute("role", "status");

    // No <form>: the sandbox the loader gives the iframe (SEC-103) has no allow-forms, so a
    // submission would be blocked before any handler ran. Buttons and keys do the work.
    const form = this.make("div", "jb-form");
    const input = this.make("textarea", "jb-input");
    input.rows = 2;
    input.maxLength = MAX_CHARS;
    input.id = "jb-input";
    const label = this.make("label", "jb-visually-hidden");
    label.htmlFor = input.id;
    const counter = this.make("span", "jb-counter");
    counter.hidden = true;
    counter.setAttribute("aria-live", "polite");
    const send = this.make("button", "jb-send");
    send.type = "button";
    form.append(label, input, counter, send);

    const panel = this.make("aside", "jb-panel");
    panel.hidden = true;
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.tabIndex = -1;
    const check = this.make("div", "jb-check");

    root.append(header, menu, log, status, check, form, panel);

    menuButton.addEventListener("click", () => this.toggleMenu());
    send.addEventListener("click", () => {
      if (this.running) {
        this.running.abort();
        return;
      }
      void this.ask(input.value);
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        // While an answer streams, Enter keeps the typed text; only the Stop button stops it.
        if (!this.running) void this.ask(input.value);
      }
    });
    input.addEventListener("input", () => this.updateCounter());
    root.addEventListener("keydown", (event) => {
      // Esc that ends an IME composition belongs to the composition, not to the page.
      if (event.key !== "Escape" || event.isComposing) return;
      if (!panel.hidden) this.closePanel();
      else if (!menu.hidden) this.toggleMenu(false);
      else this.frameClose?.close();
    });
    panel.addEventListener("keydown", (event) => this.trapFocus(event, panel));

    return { header, title, botLine, menuButton, menu, log, status, form, input, counter, send, panel, check };
  }

  /** Writes every text in the current language; the conversation itself stays as it was. */
  render(): void {
    const t = this.t;
    this.deps.root.setAttribute("lang", this.lang);
    this.doc.documentElement.setAttribute("lang", this.lang);
    this.doc.title = this.deps.config.name;
    this.el.menuButton.setAttribute("aria-label", t.menu);
    this.frameClose?.button.setAttribute("aria-label", t.closeChat);
    this.el.input.placeholder = t.askPlaceholder;
    (this.el.form.querySelector("label") as HTMLLabelElement).textContent = t.askPlaceholder;
    this.el.send.textContent = this.running ? t.stop : t.send;
    this.renderBotLine();
    this.renderMenu();
    this.renderUsage();
    // The welcome is redrawn in the new language until the first question replaces it.
    this.el.log.querySelector(".jb-welcome")?.remove();
    if (this.el.log.querySelector(".jb-turn") === null) this.renderWelcome();
  }

  private renderBotLine(): void {
    const line = this.el.botLine;
    line.replaceChildren();
    if (!this.bot) return;
    line.append(this.make("span", "", `${this.bot.name} ${this.t.answering}`));
    if (this.deps.config.bots.length > 1) {
      const change = this.make("button", "jb-link", this.t.change);
      change.type = "button";
      change.addEventListener("click", () => {
        this.running?.abort(); // its late events must not bring the old conversation back
        this.running = null; // the new bot can be asked at once
        this.bot = null;
        this.conversationId = null;
        this.el.log.replaceChildren();
        this.render();
      });
      line.append(" · ", change);
    }
  }

  private renderWelcome(): void {
    const t = this.t;
    const log = this.el.log;
    const intro = this.make("section", "jb-welcome");
    const note = this.make("p", "jb-privacy", t.privacyNote + " ");
    const privacy = safeUrl(this.deps.config.privacy_url);
    if (privacy) {
      const a = this.make("a", "", t.privacyLink);
      a.href = privacy;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      note.append(a);
    }
    intro.append(note);
    if (!this.bot) {
      intro.append(this.make("h2", "jb-subtitle", t.chooseBot));
      if (this.routes) intro.append(this.make("p", "jb-route-hint", t.routeHint));
      const cards = this.make("div", "jb-cards");
      for (const bot of this.deps.config.bots) {
        const card = this.make("button", "jb-card");
        card.type = "button";
        card.append(this.make("strong", "", bot.name), this.make("span", "", bot.description));
        card.addEventListener("click", () => {
          this.bot = bot;
          this.el.log.replaceChildren();
          this.render();
          this.el.input.focus();
          this.flushHostQuestion();
        });
        cards.append(card);
      }
      intro.append(cards);
    } else {
      const samples = this.make("div", "jb-samples");
      for (const question of this.bot.sample_questions.slice(0, 3)) {
        const chip = this.make("button", "jb-chip", question);
        chip.type = "button";
        chip.addEventListener("click", () => void this.ask(question, false));
        samples.append(chip);
      }
      intro.append(samples);
    }
    log.append(intro);
  }

  private renderMenu(): void {
    const t = this.t;
    const menu = this.el.menu;
    menu.replaceChildren();
    const other: Lang = this.lang === "tr" ? "en" : "tr";
    // Only a language the widget's bots speak is offered (an empty list: both).
    const offered = this.deps.config.languages;
    if (offered.length === 0 || offered.includes(other)) {
      const language = this.make("button", "jb-menu-item", t.language);
      language.type = "button";
      language.addEventListener("click", () => {
        this.setLanguage(other);
        this.toggleMenu(false);
      });
      menu.append(language);
    }
    const privacy = safeUrl(this.deps.config.privacy_url);
    if (privacy) {
      const a = this.make("a", "jb-menu-item", t.privacyLink);
      a.href = privacy;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      menu.append(a);
    }
    if (this.conversationId) {
      const remove = this.make("button", "jb-menu-item jb-danger", t.deleteConversation);
      remove.type = "button";
      remove.addEventListener("click", () => this.confirmDelete());
      menu.append(remove);
    }
  }

  private toggleMenu(open = this.el.menu.hidden): void {
    this.el.menu.hidden = !open;
    this.el.menuButton.setAttribute("aria-expanded", String(open));
    if (open) {
      this.renderMenu();
      (this.el.menu.querySelector("button, a") as HTMLElement | null)?.focus();
    } else {
      this.el.menuButton.focus();
    }
  }

  setLanguage(lang: Lang): void {
    this.lang = lang;
    this.t = messages(lang);
    this.render();
  }

  // --- allowance ------------------------------------------------------------------------------

  setUsage(usage: Usage | null): void {
    this.usage = usage;
    this.renderUsage();
  }

  private renderUsage(): void {
    const usage = this.usage;
    const exhausted = usage !== null && usage.remaining <= 0;
    this.scheduleUnlock(exhausted ? usage.resets_at : undefined);
    const noBots = this.deps.config.bots.length === 0;
    this.el.input.disabled = exhausted || noBots;
    this.el.send.disabled = (exhausted || noBots) && !this.running;
    let text: string | null = null;
    if (exhausted) text = this.resetText(usage.resets_at);
    else if (usage !== null && usage.remaining <= LOW_ALLOWANCE) text = format(this.t.remaining, { n: usage.remaining });
    if (text !== null) {
      this.say(text);
    } else if (this.usageText !== null && this.el.status.textContent === this.usageText) {
      this.say(""); // a renewed allowance takes its old notice with it, and nothing else
    }
    this.usageText = text;
  }

  /** A used-up allowance unlocks the input at its reset time (no refresh may come to say so);
   * should the page's clock run early, the server simply refuses once more. */
  private scheduleUnlock(resetsAt: string | null | undefined): void {
    if (resetsAt === undefined) {
      if (this.unlockTimer !== null) clearTimeout(this.unlockTimer);
      this.unlockTimer = null;
      return;
    }
    if (this.unlockTimer !== null) return;
    const at = resetsAt ? Date.parse(resetsAt) : Number.NaN;
    const wait = Number.isNaN(at) ? UNLOCK_UNKNOWN_MS : Math.min(Math.max(at - Date.now(), UNLOCK_MIN_MS), UNLOCK_MAX_MS);
    this.unlockTimer = setTimeout(() => {
      this.unlockTimer = null;
      this.setUsage(null);
    }, wait);
  }

  private resetText(resetsAt: string | null | undefined): string {
    const when = resetsAt ? new Date(resetsAt) : null;
    if (!when || Number.isNaN(when.getTime())) return this.t.exhaustedSoon;
    const time = when.toLocaleTimeString(this.lang === "tr" ? "tr-TR" : "en-GB", { hour: "2-digit", minute: "2-digit" });
    return format(this.t.exhausted, { time });
  }

  private say(text: string): void {
    this.el.status.textContent = text;
  }

  private updateCounter(): void {
    const n = this.el.input.value.length;
    this.el.counter.hidden = n < COUNTER_FROM;
    this.el.counter.textContent = format(this.t.counter, { n });
  }

  // --- a question -----------------------------------------------------------------------------

  /** `fromInput`: the question is the box's own text (the send button, Enter), so the box is
   * cleared. A sample chip or the host page's question passes false and leaves whatever the
   * visitor is typing alone. `giveBack`: a question that got no answer goes into the box when it
   * is empty, so it need not be typed again (typed and host questions; a chip can be clicked
   * again). */
  async ask(raw: string, fromInput = true, giveBack = fromInput): Promise<void> {
    const message = raw.trim();
    if (!message || this.running) return;
    if (!this.bot && !this.routes) {
      // Asked on the card screen: say so rather than drop it (the text stays in the box).
      this.say(this.deps.config.bots.length === 0 ? this.t.errorUnavailable : this.t.chooseBotFirst);
      this.el.log.querySelector<HTMLElement>(".jb-card")?.focus();
      return;
    }
    if (message.length > MAX_CHARS) return;
    if (fromInput) {
      this.el.input.value = "";
      this.updateCounter();
    }
    this.say("");
    this.el.log.querySelector(".jb-welcome")?.remove();
    // The page moves on to this question: an older one no longer chooses its assistant.
    const older = Array.from(this.el.log.querySelectorAll<HTMLButtonElement>(".jb-choose button:not(:disabled)"));
    for (const choice of older) choice.disabled = true;

    const mine = this.make("div", "jb-turn jb-user");
    mine.append(this.make("span", "jb-visually-hidden", this.t.you + ": "), this.make("p", "jb-bubble", message));
    const turn = this.newTurn(message, mine);
    this.el.log.append(mine, turn.el);

    const controller = new AbortController();
    this.running = controller;
    this.el.send.textContent = this.t.stop;
    this.el.send.disabled = false;
    let started = false;
    let failed = false;
    try {
      const body: Parameters<Api["ask"]>[1] = { message, language: this.lang };
      if (this.bot) body.bot_id = this.bot.id;
      if (this.conversationId) body.conversation_id = this.conversationId;
      for (let attempt = 0; ; attempt++) {
        // Stop (or a bot change) must not wait for the human check behind the token.
        const token = await untilAborted(this.deps.session.token(), controller.signal);
        try {
          await this.deps.api.ask(
            token,
            body,
            (event) => {
              // Only an answer's content counts as an answer: a refusal sent as an `error` event
              // (busy, used-up allowance) leaves the question to be asked again.
              if (event.name === "delta" || event.name === "replace" || event.name === "citations" || event.name === "choose_bot") started = true;
              if (event.name === "error") failed = true;
              if (!controller.signal.aborted) this.onEvent(turn, event);
            },
            controller.signal,
          );
          break;
        } catch (error) {
          // A session ended on the server (rotated key, raised human check) is refused before
          // the stream: the question goes once more with a new session.
          if (attempt > 0 || started || !(error instanceof ApiError) || error.status !== 401) throw error;
          this.deps.session.drop();
        }
      }
    } catch (error) {
      if (controller.signal.aborted) {
        turn.status.textContent = this.t.interrupted;
      } else {
        this.fail(turn, error);
        // The page's settings may be older than the widget's: routing was turned off since.
        if (!this.bot && error instanceof ApiError && error.status === 400) this.offerBots(turn, this.deps.config.bots);
      }
      failed = true;
    } finally {
      // A question that got no answer is given back, so it need not be typed again (not one left
      // behind by a bot change: it belongs to the old bot).
      if (giveBack && failed && !started && this.running === controller && this.el.input.value === "") {
        this.el.input.value = message;
        this.updateCounter();
      }
      // Nor did the page move on: the older question can still choose its assistant.
      if (failed && !started && this.running === controller) for (const choice of older) choice.disabled = false;
      turn.el.setAttribute("aria-busy", "false"); // the finished answer is announced once
      turn.status.classList.remove("jb-busy");
      if (turn.status.textContent === this.t.searching) turn.status.textContent = "";
      // A question superseded by a bot change leaves the page to the one asked since.
      if (this.running === controller) {
        this.running = null;
        this.el.send.textContent = this.t.send;
        this.renderUsage();
        this.renderMenu();
        this.flushHostQuestion();
      }
    }
  }

  private newTurn(question: string, asked: HTMLElement): Turn {
    const el = this.make("article", "jb-turn jb-bot");
    // Busy while it streams: screen readers wait for the whole answer instead of re-reading
    // every piece of it (API-050).
    el.setAttribute("aria-busy", "true");
    el.append(this.make("span", "jb-visually-hidden", this.t.bot + ": "));
    const status = this.make("p", "jb-turn-status jb-busy", this.t.searching);
    const body = this.make("div", "jb-bubble jb-answer");
    el.append(status, body);
    return { el, body, status, question, asked, text: "", citations: [], messageId: null, refused: false, degraded: false };
  }

  private onEvent(turn: Turn, event: StreamEvent): void {
    switch (event.name) {
      case "meta":
        turn.messageId = event.data.message_id;
        if (event.data.conversation_id) this.conversationId = event.data.conversation_id;
        if (!this.bot) {
          this.bot = this.botCard(event.data.bot); // the only one left on the widget answers
          this.renderBotLine();
        }
        break;
      case "routed": {
        const bot = this.botCard(event.data.bot);
        if (!bot) break;
        this.bot = bot;
        this.renderBotLine();
        turn.body.before(this.make("p", "jb-routed", `${bot.name} ${this.t.answering}`));
        break;
      }
      case "choose_bot":
        turn.status.textContent = "";
        turn.messageId = null; // nothing was answered: nothing to rate
        this.offerBots(turn, Array.isArray(event.data.candidates) ? event.data.candidates : []);
        break;
      case "suggest_switch":
        this.suggest(turn, event.data.bot, event.data.question);
        break;
      case "notice":
        if (event.data.code === "pii_masked" && !this.piiNoticeShown) {
          this.piiNoticeShown = true;
          turn.el.before(this.make("p", "jb-notice", this.t.piiMasked));
        } else if (event.data.code === "degraded_mode") {
          turn.degraded = true;
        }
        break;
      case "delta":
        turn.status.textContent = "";
        turn.text += typeof event.data.text === "string" ? event.data.text : "";
        this.renderTurn(turn);
        break;
      case "replace":
        turn.status.textContent = "";
        if (event.data.refusal) {
          turn.refused = true;
          this.renderRefusal(turn, event.data.refusal);
        } else {
          turn.text = typeof event.data.text === "string" ? event.data.text : "";
          this.renderTurn(turn);
        }
        break;
      case "citations":
        turn.citations = Array.isArray(event.data) ? event.data : [];
        if (!turn.refused) this.renderTurn(turn);
        break;
      case "done":
        if (event.data.usage) this.setUsage(event.data.usage);
        if (!event.data.refusal && turn.messageId) this.addFeedback(turn);
        break;
      case "error":
        this.fail(turn, new ApiError(event.data.status, event.data.code, null, event.data.resets_at ?? null));
        break;
    }
  }

  /** The page's own card of a bot the stream names; only a bot of this widget can be chosen. */
  private botCard(ref: BotRef | null | undefined): BotCard | null {
    return this.deps.config.bots.find((b) => b.id === ref?.id) ?? null;
  }

  /** Buttons for a question no bot was chosen for: a choice asks it again, in place of this turn. */
  private offerBots(turn: Turn, candidates: readonly BotRef[]): void {
    const bots = candidates.map((c) => this.botCard(c)).filter((b): b is BotCard => b !== null);
    if (bots.length === 0) return;
    const box = this.make("div", "jb-choose");
    box.append(this.make("p", "", this.t.chooseForQuestion));
    const options = this.make("div", "jb-samples");
    for (const bot of bots) {
      const option = this.make("button", "jb-chip", bot.name);
      option.type = "button";
      option.addEventListener("click", () => {
        if (this.running) return;
        turn.asked.remove();
        turn.el.remove();
        this.bot = bot;
        this.conversationId = null;
        this.renderBotLine();
        this.el.input.focus(); // the button is gone
        void this.ask(turn.question, false, true);
      });
      options.append(option);
    }
    box.append(options);
    turn.el.append(box);
  }

  /** Another bot suits the question better (RAG-112): offered, never switched to by itself. It
   * stands in place of a refusal, and under an answer. `standalone`: a follow-up as it reads
   * without this conversation, which the other bot does not know. */
  private suggest(turn: Turn, ref: BotRef, standalone: string | null): void {
    const bot = this.botCard(ref);
    if (!bot || bot.id === this.bot?.id) return;
    const box = this.make("div", "jb-switch");
    const go = this.make("button", "jb-chip", this.t.switchBot);
    go.type = "button";
    go.setAttribute("aria-label", `${this.t.switchBot}: ${bot.name}`);
    go.addEventListener("click", () => {
      if (this.running) return;
      // A bot answers in a conversation of its own, so the page starts anew, as with "change".
      this.bot = bot;
      this.conversationId = null;
      this.el.log.replaceChildren();
      this.renderBotLine();
      this.el.input.focus();
      void this.ask(typeof standalone === "string" && standalone ? standalone : turn.question, false, true);
    });
    box.append(this.make("p", "", format(this.t.suggestSwitch, { bot: bot.name })), go);
    if (turn.refused) turn.body.replaceChildren(box);
    else turn.el.append(box);
  }

  private renderTurn(turn: Turn): void {
    const byId = new Map(turn.citations.map((c) => [c.id, c]));
    const fragment = renderAnswer(this.doc, turn.text, (id) => {
      const c = byId.get(id);
      return c ? this.badge(c) : null;
    });
    // A redraw keeps the keyboard where it was: on the same badge or source card.
    const active = this.doc.activeElement;
    const focusables = () => Array.from(turn.body.querySelectorAll<HTMLElement>("button, a[href]"));
    const kept = active instanceof HTMLElement && turn.body.contains(active) ? focusables().indexOf(active) : -1;
    turn.body.replaceChildren(fragment);
    if (turn.citations.length > 0) turn.body.append(this.sourceCards(turn.citations));
    if (kept !== -1) focusables()[kept]?.focus();
  }

  private badge(c: Citation): HTMLElement {
    const b = this.make("button", "jb-badge", String(c.n));
    b.dataset["citation"] = c.citation_id;
    b.type = "button";
    b.setAttribute("aria-label", format(this.t.sourceBadge, { n: c.n, title: c.title ?? "" }));
    b.addEventListener("click", () => void this.openSource(c));
    return b;
  }

  private sourceCards(citations: Citation[]): HTMLElement {
    const box = this.make("section", "jb-sources");
    box.append(this.make("h3", "jb-sources-title", this.t.sources));
    const list = this.make("ol", "jb-source-list");
    for (const c of citations) {
      const item = this.make("li");
      const card = this.make("button", "jb-source");
      card.dataset["citation"] = c.citation_id;
      card.type = "button";
      const parts = [c.title, c.article_no, c.date].filter((p): p is string => typeof p === "string" && p !== "");
      card.append(this.make("span", "jb-source-n", `[${c.n}]`), this.make("span", "", parts.join(" · ")));
      card.addEventListener("click", () => void this.openSource(c));
      item.append(card);
      list.append(item);
    }
    box.append(list);
    return box;
  }

  private renderRefusal(turn: Turn, refusal: Refusal): void {
    const card = this.make("div", "jb-refusal");
    if (turn.degraded) card.append(this.make("p", "jb-degraded", this.t.degraded));
    else card.append(this.make("p", "", refusal.message));
    if (refusal.contact_info) {
      const contact = this.make("div", "jb-contact");
      if (refusal.contact_heading) contact.append(this.make("h3", "", refusal.contact_heading));
      contact.append(this.make("p", "jb-pre", refusal.contact_info));
      card.append(contact);
    }
    if (refusal.suggestions.length > 0) {
      const box = this.make("div", "jb-suggestions");
      if (refusal.suggestions_heading) box.append(this.make("h3", "", refusal.suggestions_heading));
      const list = this.make("ul");
      for (const s of refusal.suggestions) {
        const item = this.make("li");
        const href = s.url ? safeUrl(s.url) : null;
        if (href) {
          const a = this.make("a", "", s.title);
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer nofollow";
          item.append(a);
        } else {
          item.append(this.make("strong", "", s.title));
        }
        if (s.excerpt) item.append(this.make("p", "jb-excerpt", s.excerpt));
        list.append(item);
      }
      box.append(list);
      card.append(box);
    }
    turn.body.replaceChildren(card);
  }

  private fail(turn: Turn, error: unknown): void {
    const t = this.t;
    const e = error instanceof ApiError ? error : null;
    let text = error instanceof HumanCheckError ? t.errorHumanCheck : t.errorGeneric;
    if (e?.code === "usage_limit_reached") {
      this.setUsage({ remaining: 0, resets_at: e.resetsAt });
      text = this.resetText(e.resetsAt);
    } else if (e?.code === "conversation_busy") text = t.errorBusy;
    else if (e?.code === "rate_limited") text = t.errorRate;
    else if (e?.code === "request_timeout") text = t.errorTimeout;
    else if (e?.code === "stream_incomplete") text = t.errorIncomplete;
    else if (e?.code === "origin_not_allowed") text = t.errorOrigin;
    else if (e?.status === 401) {
      this.deps.session.drop();
      text = t.errorGeneric;
    } else if (e?.status === 503) text = t.errorUnavailable;
    else if (e?.status === 404 && this.conversationId) {
      this.conversationId = null; // the conversation is gone (closed or deleted): the next one starts anew
    }
    turn.status.classList.remove("jb-busy");
    turn.status.textContent = text;
    turn.status.classList.add("jb-error");
  }

  // --- feedback (RAG-140) ---------------------------------------------------------------------

  private addFeedback(turn: Turn): void {
    const t = this.t;
    const bar = this.make("div", "jb-feedback");
    const up = this.make("button", "jb-thumb", "👍");
    const down = this.make("button", "jb-thumb", "👎");
    up.type = down.type = "button";
    up.setAttribute("aria-label", t.helpful);
    down.setAttribute("aria-label", t.notHelpful);
    bar.append(up, down);
    turn.el.append(bar);
    const messageId = turn.messageId as string;
    const thanks = () => bar.replaceChildren(this.make("p", "jb-thanks", this.t.feedbackThanks));
    up.addEventListener("click", () => {
      void this.sendFeedback({ message_id: messageId, rating: "up" }).then(thanks, () => undefined);
    });
    down.addEventListener("click", () => {
      const form = this.make("div", "jb-reasons"); // no <form>: see build()
      const fieldset = this.make("fieldset");
      fieldset.append(this.make("legend", "", t.feedbackReason));
      const labels: Record<(typeof REASONS)[number], string> = {
        wrong: t.reasonWrong,
        incomplete: t.reasonIncomplete,
        irrelevant: t.reasonIrrelevant,
        outdated: t.reasonOutdated,
        other: t.reasonOther,
      };
      for (const reason of REASONS) {
        const label = this.make("label");
        const radio = this.make("input");
        radio.type = "radio";
        radio.name = `reason-${messageId}`;
        radio.value = reason;
        label.append(radio, " " + labels[reason]);
        fieldset.append(label);
      }
      const comment = this.make("textarea", "jb-comment");
      comment.maxLength = 500;
      comment.rows = 2;
      comment.setAttribute("aria-label", t.feedbackComment);
      comment.placeholder = t.feedbackComment;
      const submit = this.make("button", "jb-send", t.feedbackSend);
      submit.type = "button";
      form.append(fieldset, comment, submit);
      submit.addEventListener("click", () => {
        const chosen = form.querySelector<HTMLInputElement>("input:checked")?.value;
        const body: Parameters<Api["feedback"]>[1] = { message_id: messageId, rating: "down" };
        if (chosen) body.reason_code = chosen;
        if (comment.value.trim()) body.comment = comment.value.trim();
        void this.sendFeedback(body).then(thanks, () => undefined);
      });
      bar.replaceChildren(form);
      (fieldset.querySelector("input") as HTMLInputElement | null)?.focus();
    });
  }

  private async sendFeedback(body: Parameters<Api["feedback"]>[1]): Promise<void> {
    try {
      await this.withToken((token) => this.deps.api.feedback(token, body));
    } catch (error) {
      this.say(this.t.errorGeneric);
      throw error;
    }
  }

  /** A call with the session token; a 401 (rotated key, removed site, ended chain) drops the
   * session and the call is tried once more with a fresh one. */
  private async withToken<T>(call: (token: string) => Promise<T>): Promise<T> {
    try {
      return await call(await this.deps.session.token());
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
      this.deps.session.drop();
      return call(await this.deps.session.token());
    }
  }

  // --- a citation's detail --------------------------------------------------------------------

  private opener: HTMLElement | null = null;

  private async openSource(c: Citation): Promise<void> {
    this.opener = this.doc.activeElement as HTMLElement | null;
    const panel = this.el.panel;
    const heading = this.make("h2", "jb-panel-title", c.title ?? this.t.sources);
    heading.id = "jb-panel-title";
    panel.setAttribute("aria-labelledby", heading.id);
    const close = this.make("button", "jb-close", this.t.close);
    close.type = "button";
    close.addEventListener("click", () => this.closePanel());
    const body = this.make("div", "jb-panel-body", this.t.loading);
    panel.replaceChildren(heading, body, close);
    panel.hidden = false;
    panel.focus();
    try {
      const source = await this.withToken((token) => this.deps.api.source(token, c.citation_id));
      const meta = [source.article_no, source.date, source.page !== null ? `s. ${source.page}` : null].filter(
        (p): p is string => typeof p === "string" && p !== "",
      );
      body.replaceChildren();
      if (meta.length > 0) body.append(this.make("p", "jb-meta", meta.join(" · ")));
      if (source.snippet) body.append(this.make("blockquote", "jb-snippet", source.snippet));
      const href = source.url ? safeUrl(source.url) : null;
      if (href) {
        const a = this.make("a", "jb-original", this.t.openOriginal);
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener noreferrer nofollow";
        body.append(a);
      }
    } catch {
      body.textContent = this.t.errorGeneric;
    }
  }

  private closePanel(): void {
    this.el.panel.hidden = true;
    this.el.panel.replaceChildren();
    this.restoreFocus(this.opener);
    this.opener = null;
  }

  /** Back to the element that opened the panel; when a streaming redraw replaced it, to its
   * successor (same kind, same citation), else to the input (API-050). */
  private restoreFocus(opener: HTMLElement | null): void {
    if (opener?.isConnected) {
      opener.focus();
      return;
    }
    const citation = opener?.dataset["citation"];
    const successor = Array.from(this.el.log.querySelectorAll<HTMLElement>("[data-citation]")).find(
      (el) => el.dataset["citation"] === citation && el.className === opener?.className,
    );
    (successor ?? this.el.input).focus();
  }

  private trapFocus(event: KeyboardEvent, container: HTMLElement): void {
    if (event.key !== "Tab") return;
    const focusable = Array.from(container.querySelectorAll<HTMLElement>("a[href], button:not([disabled]), textarea, input"));
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (!first || !last) return;
    if (event.shiftKey && this.doc.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && this.doc.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  // --- deletion -------------------------------------------------------------------------------

  private confirmDelete(): void {
    const t = this.t;
    const menu = this.el.menu;
    const yes = this.make("button", "jb-menu-item jb-danger", t.deleteConfirm);
    const no = this.make("button", "jb-menu-item", t.deleteCancel);
    yes.type = no.type = "button";
    no.addEventListener("click", () => this.toggleMenu(false));
    yes.addEventListener("click", () => void this.deleteConversation());
    menu.replaceChildren(yes, no);
    no.focus();
  }

  private async deleteConversation(): Promise<void> {
    const id = this.conversationId;
    if (!id) return;
    try {
      await this.withToken((token) => this.deps.api.deleteConversation(token, id));
      this.conversationId = null;
      this.el.log.replaceChildren();
      this.toggleMenu(false);
      this.render();
      this.say(this.t.deleted);
    } catch (error) {
      this.toggleMenu(false);
      this.say(error instanceof ApiError && error.code === "conversation_busy" ? this.t.errorBusy : this.t.errorGeneric);
    }
  }
}
