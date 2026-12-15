// Cloudflare Turnstile on the chat page, solved for the session gate (action "widget_session").

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
const LIMIT_MS = 120_000; // a check left open longer fails, so no question waits forever

interface TurnstileApi {
  render(el: HTMLElement, options: Record<string, unknown>): string;
  remove(id: string): void;
}

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

export class HumanCheckError extends Error {}

export type HumanCheck = (siteKey: string, mode: "invisible" | "always", host: HTMLElement) => Promise<string>;

let loading: Promise<TurnstileApi> | null = null;

function load(doc: Document): Promise<TurnstileApi> {
  const view = doc.defaultView;
  if (view?.turnstile) return Promise.resolve(view.turnstile);
  loading ??= new Promise<TurnstileApi>((resolve, reject) => {
    const script = doc.createElement("script");
    script.src = SCRIPT;
    script.async = true;
    script.addEventListener("load", () => (view?.turnstile ? resolve(view.turnstile) : reject(new HumanCheckError("turnstile"))));
    script.addEventListener("error", () => reject(new HumanCheckError("turnstile")));
    doc.head.appendChild(script);
  }).catch((error: unknown) => {
    loading = null; // a failed load is tried again on the next question
    throw error;
  });
  return loading;
}

/** A fresh, single-use token; "always" shows the interactive check in `host`. */
export const turnstile: HumanCheck = async (siteKey, mode, host) => {
  const api = await load(host.ownerDocument);
  return new Promise<string>((resolve, reject) => {
    let id: string | null = null;
    let settled = false;
    const finish = (token: string | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(limit);
      if (id !== null) api.remove(id);
      if (token) resolve(token);
      else reject(new HumanCheckError("turnstile"));
    };
    const limit = setTimeout(() => finish(null), LIMIT_MS);
    id = api.render(host, {
      sitekey: siteKey,
      action: "widget_session",
      appearance: mode === "always" ? "always" : "interaction-only",
      callback: (token: string) => finish(typeof token === "string" && token ? token : null),
      "error-callback": () => finish(null),
      "timeout-callback": () => finish(null),
      "expired-callback": () => finish(null),
      "unsupported-callback": () => finish(null),
    });
    // A callback run inside render() found no id to remove: the widget goes now, or the next
    // check would find the host already taken.
    if (settled) api.remove(id);
  });
};
