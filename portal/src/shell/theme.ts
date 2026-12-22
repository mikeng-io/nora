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
}

/** The colour scheme chosen on this device; it is a device setting, never Nora's. */
export const theme = store<Theme>(saved());
apply(theme.get());

export function setTheme(next: Theme) {
  attempt(() => (next === "auto" ? localStorage.removeItem(KEY) : localStorage.setItem(KEY, next)), undefined);
  apply(next);
  theme.set(next);
}
