import { useSyncExternalStore } from "react";
import { theme } from "./theme";

const device = matchMedia("(prefers-color-scheme: dark)");

/** Whether the page is dark now, for what CSS cannot colour. */
export const isDark = () => theme.get() === "dark" || (theme.get() === "auto" && device.matches);

function subscribe(l: () => void) {
  device.addEventListener("change", l);
  const off = theme.subscribe(l);
  return () => (device.removeEventListener("change", l), off());
}
export const useDark = () => useSyncExternalStore(subscribe, isDark);
