import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, test } from "vitest";
import { setTheme, theme } from "./theme";

afterEach(() => { setTheme("auto"); document.head.replaceChildren(); });

test("the browser's own bar goes with the theme that was chosen, and with the device's when none was", () => {
  const page = new DOMParser().parseFromString(readFileSync(join(import.meta.dirname, "../../index.html"), "utf8"), "text/html");
  const bars = [...page.querySelectorAll<HTMLMetaElement>("meta[name=theme-color]")], when = () => bars.map((b) => `${b.dataset.in}: ${b.getAttribute("media")}`);
  document.head.append(...bars);
  const device = when();
  expect(device).toEqual(["light: (prefers-color-scheme: light)", "dark: (prefers-color-scheme: dark)"]);
  setTheme("dark");
  expect(when()).toEqual(["light: not all", "dark: all"]);
  setTheme("light");
  expect(when()).toEqual(["light: all", "dark: not all"]);
  setTheme("auto");
  expect(when()).toEqual(device);
});

test("a choice made on another open page is taken up, and before anything is drawn it stands already", () => {
  const shows = () => [theme.get(), document.documentElement.dataset.theme];
  localStorage.setItem("nora.theme", "dark");
  dispatchEvent(new StorageEvent("storage", { key: "nora.other" }));
  expect(shows()).toEqual(["auto", undefined]);
  dispatchEvent(new StorageEvent("storage", { key: "nora.theme" }));
  expect(shows()).toEqual(["dark", "dark"]);
  // The script in the head of the built page reads what is kept here.
  setTheme("light");
  delete document.documentElement.dataset.theme;
  new Function(readFileSync(join(import.meta.dirname, "../../theme.js"), "utf8"))();
  expect(shows()).toEqual(["light", "light"]);
});
