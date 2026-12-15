// Cloudflare Turnstile on the chat page, solved for the session gate (action "widget_session").

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";

interface TurnstileApi {
  render(el: HTMLElement, options: Record<string, unknown>): string;
  reset(id: string): void;
  remove(id: string): void;
}

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

export type HumanCheck = (siteKey: string, mode: "invisible" | "always", host: HTMLElement) => Promise<string>;

let loading: Promise<TurnstileApi> | null = null;

function load(doc: Document): Promise<TurnstileApi> {
  if (loading) return loading;
  loading = new Promise((resolve, reject) => {
    const view = doc.defaultView;
    if (view?.turnstile) return resolve(view.turnstile);
    const script = doc.createElement("script");
    script.src = SCRIPT;
    script.async = true;
    script.addEventListener("load", () => (view?.turnstile ? resolve(view.turnstile) : reject(new Error("turnstile"))));
    script.addEventListener("error", () => {
      loading = null;
      reject(new Error("turnstile"));
    });
    doc.head.appendChild(script);
  });
  return loading;
}

/** A fresh, single-use token; "always" shows the interactive check in `host`. */
export const turnstile: HumanCheck = async (siteKey, mode, host) => {
  const api = await load(host.ownerDocument);
  return new Promise<string>((resolve, reject) => {
    const id = api.render(host, {
      sitekey: siteKey,
      action: "widget_session",
      appearance: mode === "always" ? "always" : "interaction-only",
      callback: (token: string) => {
        api.remove(id);
        resolve(token);
      },
      "error-callback": () => {
        api.remove(id);
        reject(new Error("turnstile"));
      },
    });
  });
};
