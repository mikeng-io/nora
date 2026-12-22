import { useSyncExternalStore } from "react";
import { store } from "./store";
import { theme } from "./theme";

const device = matchMedia("(prefers-color-scheme: dark)");

/** Whether the page is being put on paper, which is light and shows everything. */
export const onPaper = store(false);

/** Whether the page is dark now, for what CSS cannot colour. */
export const isDark = () => !onPaper.get() && (theme.get() === "dark" || (theme.get() === "auto" && device.matches));

function subscribe(l: () => void) {
  device.addEventListener("change", l);
  const off = [theme.subscribe(l), onPaper.subscribe(l)];
  return () => (device.removeEventListener("change", l), off.forEach((o) => o()));
}
export const useDark = () => useSyncExternalStore(subscribe, isDark);
