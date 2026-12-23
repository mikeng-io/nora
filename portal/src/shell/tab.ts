import { useMatches } from "@tanstack/react-router";
import { useLayoutEffect } from "react";
import { language, t, type MessageKey } from "../i18n";

declare module "@tanstack/react-router" {
  /** Every page says which place it is of. */
  interface StaticDataRouteOption { called: MessageKey | "Nora" }
}

/** Calls the tab after the place that is open. The browser keeps that in its history, so it is never a name or words that Nora holds;
    a document alone calls itself by its title, after this. */
export function useTab() {
  const { id, called } = useMatches({ select: (all) => ({ id: all.at(-1)!.id, called: all.at(-1)!.staticData.called }) });
  language.use();
  const name = called === "Nora" ? called : `${t(called)} · Nora`;
  useLayoutEffect(() => { document.title = name; }, [id, name]);
}
