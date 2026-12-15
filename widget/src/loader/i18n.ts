// The loader's own few texts (API-052). Kept apart from the hosted page's dictionary so the
// loader stays small; the page has the full set.

export type LoaderLang = "tr" | "en";

export interface LoaderMessages {
  open: string;
  close: string;
  frameTitle: string;
}

export const loaderMessages: Record<LoaderLang, LoaderMessages> = {
  tr: { open: "Sohbeti aç", close: "Sohbeti kapat", frameTitle: "Sohbet asistanı" },
  en: { open: "Open chat", close: "Close chat", frameTitle: "Chat assistant" },
};

/** The first candidate naming Turkish or English ("en-GB" counts as English), or null. */
export function firstLang(...candidates: readonly (string | null | undefined)[]): LoaderLang | null {
  for (const candidate of candidates) {
    const base = (candidate ?? "").trim().toLowerCase().split("-")[0];
    if (base === "tr" || base === "en") return base;
  }
  return null;
}
