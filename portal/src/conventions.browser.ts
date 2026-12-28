// What conventions.test.ts can't judge, having no layout: contrast, and names as a browser makes them. Run by
// `npm run check:browser` over a build of the sample. Time on a page is the test's own, so no speed counts. Contrast
// that axe can't work out, as of words over a drawing, it calls incomplete, and that is not seen here.
import { createRequire } from "node:module";
import type axe from "axe-core";
import { chromium, type Browser } from "playwright-core";
import { preview, type PreviewServer } from "vite";
import { afterAll, beforeAll, expect, test } from "vitest";
import { DESKTOP, FOLDS, MISSING, PAGES, PHONE, UNREAD } from "./conventions.pages";
import { RED, IN_BROWSER, KEPT } from "./conventions.red";

const RULES = [
  "color-contrast", "label-content-name-mismatch", "button-name", "link-name", "input-button-name", "input-image-alt", "label", "select-name",
  "aria-command-name", "aria-input-field-name", "aria-toggle-field-name", "aria-dialog-name", "aria-meter-name", "aria-progressbar-name", "aria-tooltip-name",
  "aria-treeitem-name", "summary-name", "image-alt", "role-img-alt", "svg-img-alt", "frame-title",
];

const listed = new Set(Object.values(IN_BROWSER).flat());
/** A name that jsdom finds missing too stands in its list, and once is enough. */
const already = new Set([...Object.values(RED), ...KEPT.map((one) => one.faults)].flat());
const seen = new Set<string>();

let server: PreviewServer, browser: Browser;
beforeAll(async () => {
  server = await preview({ build: { outDir: "node_modules/.sample-dist" }, preview: { port: 0 } });
  browser = await chromium.launch({ executablePath: process.env.NORA_TEST_CHROME || undefined });
});
afterAll(async () => {
  await browser?.close();
  await server?.close();
});

async function inspect(width: number, path: string, shows: string, address: string, unread: boolean): Promise<string[]> {
  const context = await browser.newContext({ baseURL: server.resolvedUrls!.local[0]!, viewport: { width, height: 900 }, colorScheme: "light", reducedMotion: "reduce", serviceWorkers: "block", locale: "en", timezoneId: "Asia/Hong_Kong" });
  try {
    await context.addInitScript({ path: createRequire(import.meta.url).resolve("axe-core/axe.min.js") });
    if (unread) await context.addInitScript(() => sessionStorage.setItem("nora.sample", "unread"));
    await context.clock.install({ time: new Date("2026-12-24T06:06:00Z") });
    const page = await context.newPage();
    let inFlight = 0;
    page.on("request", () => inFlight++).on("requestfinished", () => inFlight--).on("requestfailed", () => inFlight--);
    await page.goto(path);
    await page.addStyleTag({ content: "*, *::before, *::after { animation: none !important; transition: none !important }" });
    // One second of the page's time in which nothing but a figure changes, with nothing still to arrive.
    let was = "";
    for (let turn = 0, still = 0; still < 5; turn++) {
      if (turn === 300) throw new Error(`${path} never showed "${shows}" and stood still:\n${(await page.innerText("body")).slice(0, 600)}`);
      await page.clock.runFor(200);
      const now = await page.evaluate((shows) => {
        const text = [...document.body.querySelectorAll("*")].filter((el) => !el.closest(".rail, .convo, script, style")).flatMap((el) => [...el.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent)).join("\n");
        // The shape that stands in until the app is here stays in the document, hidden, and waits for nothing.
        const waits = [...document.querySelectorAll("[data-slot=skeleton], .tacked")].some((el) => !el.closest("#opening"));
        const drawn = (!document.querySelector(".frame") || !!document.querySelector(".convo > *")) && !waits && text.includes(shows);
        return { drawn, html: document.body.innerHTML.replace(/\d+(?:\.\d+)?/g, "0") };
      }, shows);
      still = inFlight === 0 && now.drawn && now.html === was ? still + 1 : 0;
      was = now.html;
      // What is folded is opened, and the page stands still once more.
      if (still === 5 && (await page.locator(FOLDS).count())) {
        await page.locator(FOLDS).evaluateAll((all) => all.forEach((fold) => (fold as HTMLElement).click()));
        still = 0;
      }
    }
    // axe waits by the clock, which runs again for it.
    await context.clock.resume();
    const judge = async (rules: string[], look: string) => {
      const found = await page.evaluate(async ([rules, address]) => {
        const { violations } = await (window as unknown as { axe: typeof axe }).axe.run(document, { runOnly: { type: "rule", values: rules }, resultTypes: ["violations"] });
        return violations.flatMap(({ id, nodes }) => nodes.map((node) => {
          const el = document.querySelector(String(node.target[0]));
          const where = el?.closest(".rail") ? (address.startsWith("/panel") ? "panel menu" : "menu") : el?.closest(".convo") ? "conversation" : address;
          const { fgColor, bgColor } = (node.any[0]?.data ?? {}) as { fgColor?: string; bgColor?: string };
          return { where, id, colours: id === "color-contrast" ? ` ${fgColor} on ${bgColor}` : "" };
        }));
      }, [rules, address] as const);
      // Contrast is a matter of the colours, so it is told with them; a name is the same in every colour.
      return found.filter(({ where, id }) => !already.has(`${where} | axe ${id}`)).map(({ where, id, colours }) => `${where} | axe ${id}${colours && `${colours} (${look})`}`);
    };
    const faults = await judge(RULES, width === PHONE ? "phone" : "light");
    // The two darks differ from the light page in their colours alone, which the browser changes where it stands.
    if (width === DESKTOP) {
      await page.emulateMedia({ colorScheme: "dark" });
      faults.push(...await judge(["color-contrast"], "black"));
      await page.evaluate(() => { document.documentElement.dataset.night = "navy"; });
      faults.push(...await judge(["color-contrast"], "navy"));
    }
    return faults;
  } finally {
    await context.close();
  }
}

type Walked = [how: string, width: number, unread: boolean, path: string, shows: string, address: string];
const as = (how: string, width: number, pages: typeof PAGES, unread = false) => pages.map(([path, shows, address = path]): Walked => [how, width, unread, path, shows, address]);
// What can't be read looks alike on every page, so three kinds stand for all: a page, one of the panel, one single thing.
const FEW = UNREAD.filter(([path]) => ["/", "/panel/connections", "/documents/doc-boiler"].includes(path));
const WALK = [...as("at a desk", DESKTOP, PAGES), ...as("on a phone", PHONE, PAGES), ...as("not there", DESKTOP, MISSING), ...as("unread", DESKTOP, FEW, true)];
let walked = 0;
test.each(WALK.map(([how, width, unread, path, shows, address]) => [how, path, width, unread, shows, address] as const))("%s: %s", async (_how, path, width, unread, shows, address) => {
  walked++;
  const faults = await inspect(width, path, shows, address, unread);
  faults.forEach((fault) => seen.add(fault));
  expect([...new Set(faults)].filter((fault) => !listed.has(fault)).sort(), "not in IN_BROWSER of conventions.red.ts").toEqual([]);
});

test("every entry of the browser's list still applies, and stands there once", () => {
  const entries = Object.values(IN_BROWSER).flat();
  expect(entries.filter((entry, i) => entries.indexOf(entry) !== i)).toEqual([]);
  expect(walked, "not every page was walked: run the whole file").toBe(WALK.length);
  expect(entries.filter((entry) => !seen.has(entry)), "repaired: take it out of conventions.red.ts").toEqual([]);
});
