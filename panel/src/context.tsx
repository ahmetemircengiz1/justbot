import { createContext, useContext } from "react";
import type { Api } from "./api/client";
import type { Lang, Messages } from "./i18n";

export interface PanelContext {
  api: Api;
  t: Messages;
  lang: Lang;
  setLang: (lang: Lang) => void;
}

export const Ctx = createContext<PanelContext | null>(null);

export function usePanel(): PanelContext {
  const value = useContext(Ctx);
  if (!value) throw new Error("usePanel outside the panel provider");
  return value;
}
