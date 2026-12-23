import { attempt, store } from "./store";

export type Theme = "auto" | "light" | "dark";
const KEY = "nora.theme";

function saved(): Theme {
  const v = attempt(() => localStorage.getItem(KEY), null);
  return v === "light" || v === "dark" ? v : "auto";
}

function apply(theme: Theme) {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  // The browser's own bar takes the colour of the page, whatever the device asks for.
  for (const bar of document.querySelectorAll<HTMLMetaElement>("meta[name=theme-color]")) {
    const { in: of } = bar.dataset;
    bar.setAttribute("media", theme === "auto" ? `(prefers-color-scheme: ${of})` : theme === of ? "all" : "not all");
  }
}

/** The colour scheme chosen on this device; it is a device setting, never Nora's. */
export const theme = store<Theme>(saved());
apply(theme.get());

export function setTheme(next: Theme) {
  attempt(() => (next === "auto" ? localStorage.removeItem(KEY) : localStorage.setItem(KEY, next)), undefined);
  apply(next);
  theme.set(next);
}

// Every open page of the device follows the choice made on one.
addEventListener("storage", (e) => { if (e.key === KEY || e.key === null) { apply(saved()); theme.set(saved()); } });
