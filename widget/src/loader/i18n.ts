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

/** `data-lang` first, then the widget's default, then the host page's own `lang`. */
export function loaderLang(...candidates: (string | null | undefined)[]): LoaderLang {
  for (const candidate of candidates) {
    const base = (candidate ?? "").trim().toLowerCase().split("-")[0];
    if (base === "tr" || base === "en") return base;
  }
  return "tr";
}
