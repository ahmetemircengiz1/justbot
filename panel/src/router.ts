// A small path router under /admin (no dependency): the History API and one parse function.
import { useCallback, useEffect, useState } from "react";

export const BASE = "/admin";
const PUBLIC_ID = /^[a-z]{3,4}_[0-9A-Za-z]{22}$/;

export type Route =
  | { name: "home" }
  | { name: "institution"; institutionId: string }
  | { name: "bots"; institutionId: string }
  | { name: "bot"; institutionId: string; botId: string }
  | { name: "sources"; institutionId: string; botId: string }
  | { name: "console"; institutionId: string; botId: string }
  | { name: "document"; institutionId: string; botId: string; documentId: string }
  | { name: "widgets"; institutionId: string }
  | { name: "widget"; institutionId: string; widgetId: string }
  | { name: "conversations"; institutionId: string }
  | { name: "conversation"; institutionId: string; conversationId: string }
  | { name: "members"; institutionId: string }
  | { name: "audit"; institutionId: string }
  | { name: "settings"; institutionId: string }
  | { name: "gaps"; institutionId: string }
  | { name: "domains"; institutionId: string }
  | { name: "apiKeys"; institutionId: string }
  | { name: "crawl"; institutionId: string; botId: string }
  | { name: "conflicts"; institutionId: string; botId: string }
  | { name: "collections"; institutionId: string; botId: string }
  | { name: "sessions" }
  | { name: "notFound" };

/** The route for a path. Only well-formed ids reach a screen: anything else is "not found". */
export function parseRoute(pathname: string): Route {
  if (pathname !== BASE && !pathname.startsWith(BASE + "/")) return { name: "notFound" };
  const parts = pathname.slice(BASE.length).split("/").filter(Boolean);
  if (parts.length === 0) return { name: "home" };
  if (parts.length === 2 && parts[0] === "account" && parts[1] === "sessions") return { name: "sessions" };
  const [first, institutionId, section, botId] = parts;
  if (first !== "i" || !institutionId || !isId(institutionId, "inst")) return { name: "notFound" };
  if (parts.length === 2) return { name: "institution", institutionId };
  if (parts.length === 3 && section === "members") return { name: "members", institutionId };
  if (parts.length === 3 && section === "audit") return { name: "audit", institutionId };
  if (parts.length === 3 && section === "settings") return { name: "settings", institutionId };
  if (parts.length === 3 && section === "gaps") return { name: "gaps", institutionId };
  if (parts.length === 3 && section === "domains") return { name: "domains", institutionId };
  if (parts.length === 3 && section === "api-keys") return { name: "apiKeys", institutionId };
  if (section === "widgets") {
    if (parts.length === 3) return { name: "widgets", institutionId };
    const widgetId = parts[3];
    if (parts.length === 4 && widgetId && isId(widgetId, "wdg")) return { name: "widget", institutionId, widgetId };
    return { name: "notFound" };
  }
  if (section === "conversations") {
    if (parts.length === 3) return { name: "conversations", institutionId };
    const conversationId = parts[3];
    if (parts.length === 4 && conversationId && isId(conversationId, "cnv")) return { name: "conversation", institutionId, conversationId };
    return { name: "notFound" };
  }
  if (section !== "bots") return { name: "notFound" };
  if (parts.length === 3) return { name: "bots", institutionId };
  if (!botId || !isId(botId, "bot")) return { name: "notFound" };
  if (parts.length === 4) return { name: "bot", institutionId, botId };
  if (parts.length === 5 && parts[4] === "sources") return { name: "sources", institutionId, botId };
  if (parts.length === 5 && parts[4] === "console") return { name: "console", institutionId, botId };
  if (parts.length === 5 && parts[4] === "crawl") return { name: "crawl", institutionId, botId };
  if (parts.length === 5 && parts[4] === "conflicts") return { name: "conflicts", institutionId, botId };
  if (parts.length === 5 && parts[4] === "collections") return { name: "collections", institutionId, botId };
  const documentId = parts[5];
  if (parts.length === 6 && parts[4] === "documents" && documentId && isId(documentId, "doc")) {
    return { name: "document", institutionId, botId, documentId };
  }
  return { name: "notFound" };
}

function isId(value: string, prefix: string): boolean {
  return PUBLIC_ID.test(value) && value.startsWith(prefix + "_");
}

export function href(route: Route): string {
  switch (route.name) {
    case "home":
    case "notFound":
      return BASE + "/";
    case "sessions":
      return BASE + "/account/sessions";
    case "institution":
      return `${BASE}/i/${route.institutionId}`;
    case "members":
      return `${BASE}/i/${route.institutionId}/members`;
    case "audit":
      return `${BASE}/i/${route.institutionId}/audit`;
    case "settings":
      return `${BASE}/i/${route.institutionId}/settings`;
    case "gaps":
      return `${BASE}/i/${route.institutionId}/gaps`;
    case "domains":
      return `${BASE}/i/${route.institutionId}/domains`;
    case "apiKeys":
      return `${BASE}/i/${route.institutionId}/api-keys`;
    case "crawl":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/crawl`;
    case "conflicts":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/conflicts`;
    case "collections":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/collections`;
    case "bots":
      return `${BASE}/i/${route.institutionId}/bots`;
    case "widgets":
      return `${BASE}/i/${route.institutionId}/widgets`;
    case "widget":
      return `${BASE}/i/${route.institutionId}/widgets/${route.widgetId}`;
    case "conversations":
      return `${BASE}/i/${route.institutionId}/conversations`;
    case "conversation":
      return `${BASE}/i/${route.institutionId}/conversations/${route.conversationId}`;
    case "bot":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}`;
    case "sources":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/sources`;
    case "console":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/console`;
    case "document":
      return `${BASE}/i/${route.institutionId}/bots/${route.botId}/documents/${route.documentId}`;
  }
}

export function useRoute(win: Window = window): [Route, (route: Route, replace?: boolean) => void] {
  const [route, setRoute] = useState<Route>(() => parseRoute(win.location.pathname));
  useEffect(() => {
    const onPop = () => setRoute(parseRoute(win.location.pathname));
    win.addEventListener("popstate", onPop);
    return () => win.removeEventListener("popstate", onPop);
  }, [win]);
  const navigate = useCallback(
    (next: Route, replace = false) => {
      const url = href(next);
      if (replace) win.history.replaceState(null, "", url);
      else win.history.pushState(null, "", url);
      setRoute(parseRoute(url));
    },
    [win],
  );
  return [route, navigate];
}
