import { join } from "node:path";
import { build, type Rolldown } from "vite";
import { afterEach, beforeAll, expect, test, vi } from "vitest";
import { onPaper } from "../shell/dark";
import { setTheme } from "../shell/theme";
import { token } from "./Diagram";

const device = vi.hoisted(() => { const d = { matches: false, addEventListener() {}, removeEventListener() {} }; vi.stubGlobal("matchMedia", () => d); return d; });
let css = "";
// As it is built: that settles each colour where it is named, and the source where it is used.
beforeAll(async () => {
  const root = join(import.meta.dirname, "../..");
  const { output } = await build({ root, logLevel: "silent", build: { write: false, rolldownOptions: { input: join(root, "src/styles.css") } } }) as Rolldown.RolldownOutput;
  const built = output.flatMap((o) => (o.type === "asset" && o.fileName.endsWith(".css") ? [String(o.source)] : []));
  expect(built.length).toBe(1);
  css = built[0]!;
});
afterEach(() => { onPaper.set(false); setTheme("auto"); document.head.replaceChildren(); });

const LIGHT = ["#fefdfa", "#ede9e1", "#1a2134", "#bfb6a5", "#6b6253"], DARK = ["#1b1e23", "#22252c", "#e8edf8", "#525b6c", "#bbc4d8"];
const colours = () => ["--raised", "--p4", "--ink", "--p8", "--p11"].map(token);

test.each([["light", LIGHT], ["dark", DARK]])("on a %s device a drawing has the colours of the theme, and on paper the light ones in any", (is, own) => {
  device.matches = is === "dark";
  // What holds on such a device is made to hold here, where there is none.
  const told = "(prefers-color-scheme:dark)";
  expect(css).toContain(told);
  document.head.append(Object.assign(document.createElement("style"), { textContent: device.matches ? css.replaceAll(told, "screen") : css }));
  for (const [theme, shown] of [["auto", own], ["light", LIGHT], ["dark", DARK]] as const) {
    setTheme(theme);
    expect(colours()).toEqual(shown);
    onPaper.set(true);
    expect(colours()).toEqual(LIGHT);
    onPaper.set(false);
  }
});

test("asking for a colour is no change of theme to who watches the page for one", () => {
  const watch = new MutationObserver(() => {});
  watch.observe(document, { subtree: true, attributes: true, attributeFilter: ["data-theme"] });
  token("--ink");
  expect(watch.takeRecords()).toEqual([]);
});
