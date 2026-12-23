import { useMatches } from "@tanstack/react-router";
import { useLayoutEffect } from "react";
import { language, t, type MessageKey } from "../i18n";
import { store } from "./store";

declare module "@tanstack/react-router" {
  /** Every page says which place it is of. */
  interface StaticDataRouteOption { called: MessageKey | "Nora" }
}

const own = store<string | null>(null);

/** Calls the tab after the place that is open, or after what the page calls itself. The browser keeps that in its history, so a
    place is never a name or words that Nora holds: a document alone calls itself by its title. */
export function useTab() {
  const called = useMatches({ select: (all) => all.at(-1)!.staticData.called });
  language.use();
  own.use();
  const place = called === "Nora" ? called : t(called);
  // Read as it is now: the page that opened has said its name by the time this runs, and the one before has taken its own back.
  useLayoutEffect(() => { const name = own.get() ?? place; document.title = name === "Nora" ? name : `${name} · Nora`; });
}

/** What the open page calls itself, for as long as it shows what the name is of. */
export function useOwnName(name: string | undefined) {
  useLayoutEffect(() => { if (name) { own.set(name); return () => own.set(null); } }, [name]);
}
