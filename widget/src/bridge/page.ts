// The hosted page's side of the widget.js bridge (SEC-103). It talks only to its direct parent,
// and only when that parent's origin is the embedding origin the page already worked out
// (location.ancestorOrigins, or the referrer the loader's iframe sends): every message in is
// checked for that exact window and origin, and every message out is addressed to that origin.

import { parseLoaderMessage, wire, type PageMessage } from "./protocol";

export interface BridgeHandlers {
  /** The loader answered: the page is in its frame and may offer a close button. */
  embedded(): void;
  /** The host page called Justbot.ask(text); `text` is already a valid question. Call `taken`
   * once it is really asked (not while it only waits): until then the loader keeps it and sends
   * it again if this page reloads. */
  ask(text: string, taken: () => void): void;
}

export interface Bridge {
  /** Asks the loader to hide the frame. */
  close(): void;
}

export function startBridge(win: Window, embedOrigin: string | null, handlers: BridgeHandlers): Bridge | null {
  const parent = win.parent;
  if (!embedOrigin || !parent || parent === win) return null;
  const post = (message: PageMessage) => parent.postMessage(wire(message), embedOrigin);
  let linked = false;
  win.addEventListener("message", (event: MessageEvent) => {
    if (event.source !== parent || event.origin !== embedOrigin) return;
    const message = parseLoaderMessage(event.data);
    if (!message) return;
    if (message.type === "init") {
      if (!linked) {
        linked = true;
        handlers.embedded();
      }
    } else if (linked) {
      const text = message.text;
      handlers.ask(text, () => post({ type: "taken", text }));
    }
  });
  post({ type: "ready" });
  return { close: () => linked && post({ type: "close" }) };
}
