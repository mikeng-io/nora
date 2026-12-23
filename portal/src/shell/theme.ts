import { attempt, store } from "./store";

export type Theme = "auto" | "light" | "dark";
/** What dark is on this device: black, or the navy of her vest. */
export type Night = "black" | "navy";
const KEY = "nora.theme", NIGHT = "nora.night";
/** Each night's page, for the browser's own bar, which reads no stylesheet. */
const GROUND: Record<Night, string> = { black: "#0D0E10", navy: "#0E1220" };

function saved(): Theme {
  const v = attempt(() => localStorage.getItem(KEY), null);
  return v === "light" || v === "dark" ? v : "auto";
}

const savedNight = (): Night => (attempt(() => localStorage.getItem(NIGHT), null) === "navy" ? "navy" : "black");

function darken(night: Night) {
  if (night === "black") delete document.documentElement.dataset.night;
  else document.documentElement.dataset.night = night;
  document.querySelector("meta[name=theme-color][data-in=dark]")?.setAttribute("content", GROUND[night]);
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
export const night = store<Night>(savedNight());
darken(night.get());

export function setTheme(next: Theme) {
  attempt(() => (next === "auto" ? localStorage.removeItem(KEY) : localStorage.setItem(KEY, next)), undefined);
  apply(next);
  theme.set(next);
}

export function setNight(next: Night) {
  attempt(() => (next === "black" ? localStorage.removeItem(NIGHT) : localStorage.setItem(NIGHT, next)), undefined);
  darken(next);
  night.set(next);
}

// Every open page of the device follows the choice made on one.
addEventListener("storage", (e) => {
  if (e.key === KEY || e.key === null) { apply(saved()); theme.set(saved()); }
  if (e.key === NIGHT || e.key === null) { darken(savedNight()); night.set(savedNight()); }
});
