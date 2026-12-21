import { store } from "./store";

export type Theme = "auto" | "light" | "dark";
const KEY = "nora.theme";

function saved(): Theme {
  const v = localStorage.getItem(KEY);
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
  if (next === "auto") localStorage.removeItem(KEY);
  else localStorage.setItem(KEY, next);
  apply(next);
  theme.set(next);
}
