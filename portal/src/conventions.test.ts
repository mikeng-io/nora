// @vitest-environment node
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import type axe from "axe-core";
import { chromium, type Page } from "playwright-core";
import { createServer } from "vite";
import { expect, test } from "vitest";
import { en } from "./i18n/en";
import { hant } from "./i18n/zh-Hant";
import { hans } from "./i18n/zh-Hans";
import { en as panel } from "./panel/words/en";
import { hant as traditional } from "./panel/words/zh-Hant";
import { hans as simplified } from "./panel/words/zh-Hans";
import { PAGES } from "./panel/names";


const source = readFileSync(createRequire(import.meta.url).resolve("axe-core/axe.min.js"), "utf8");
const contract = JSON.parse(readFileSync("contract/v1.json", "utf8")).paths;
const core: string[] = JSON.parse(readFileSync("../nora/agent/catalog/entries/__init__.py", "utf8")
  .split("_KEY_ORDER = ")[1]!.split("\nNATIVE_TOOLS")[0]!.replace(/,\s*\]/, "]"));
const code = new RegExp(String.raw`\b(?:passes|pass|wakes?|claims?|occasions?|units?|instances?|credentials?|rosters?|[a-f0-9]{32,}|${core.filter(t => t.includes("_")).join("|")})\b`, "gi");
const old = /\b(?:the portal|this app|the operator|this instance|pair|link the phone again|her regular look back|remembering)\b|主頁|主页|這個網站|这个网站|重新連結手機|重新关联手机|定期的?[回迴][顧顾]/gi;

function words(text: string) {
  const plain = text.replace(/\{\w+\}/g, "");
  return [...plain.match(code) ?? []].map(w => "W1 " + w.toLowerCase()).concat(
    [...plain.match(old) ?? []].map(w => "W2 " + w.toLowerCase()));
}

const collections = ["threads", "people", "rooms", "documents", "files"];
const single = ["/", "/sign-in", "/sign-in/issuer/$step", "/approve", "/set-up", "/privacy", "/terms", "/circle", "/graph", "/pictures", "/nora", "/music", "/documents", "/you", "/settings", "/api", "/health", "/panel", "/panel/$page", "/panel/$page/$item", "/$"];
const allowed = (path: string) => single.includes(path) || collections.some(c => path === `/${c}/$id`);
const names = {
  "/health": ["Health", "system/health"], "/panel/health": ["Health", "system/health"],
  "/panel/people": ["People", "management/people"], "/panel/rooms": ["Groups and rooms", "management/rooms"],
  "/panel/connections": ["Connections", "management/connections"], "/panel/usage": ["Usage", "management/usage"],
  "/panel/behaviour": ["Behaviour", "management/settings"], "/panel/activity": ["Activity", "management/passes"],
  "/panel/instance": ["This Nora", ""], "/panel": ["Overview", ""], "/panel/set-up": ["Set up", "management/set-up-steps"],
} as const;

function address(path: string, opened: string) {
  const url = new URL(opened, "https://sample.test");
  const id = path.split("?")[0]!.split("/").at(-1)!;
  return [
    ...(!/^[a-z0-9-]{1,32}$/.test(id) || /^(pass-|change-|wake-)|^[a-f0-9]{32}$/.test(id) ? ["A2"] : []),
    ...(url.pathname !== path.split("?")[0] ? ["A3"] : []),
    ...(url.search || path.includes("?") ? ["A4"] : []),
  ];
}

// Run in the browser. A missing landmark is a failure even when axe finds no other problem.
async function inspect() {
  const all = (s: string) => [...document.querySelectorAll<HTMLElement>(s)];
  const faults: string[] = [];
  for (const tag of ["main", "h1"]) if (all(tag).length !== 1) faults.push("S7 " + tag + "=" + all(tag).length);
  if (all(":is(th,h1,h2,h3,h4,h5,h6,[role=columnheader],.cp-heads)[aria-hidden=true],.cp-named [aria-hidden=true]:not(svg)").length) faults.push("T2 hidden");
  if (all("button.cp-by,button[aria-sort],button[aria-label^='Sort by ' i],[aria-sort] button").some(b => !b.closest("th"))) faults.push("T2 sort");
  for (const table of all("table")) {
    if (!table.querySelector("caption")?.textContent?.trim()) faults.push("T2 caption");
    if (!table.querySelector("thead th[scope=col]") || table.querySelector("thead td,thead th:not([scope=col])")) faults.push("T2 column");
    if ([...table.querySelectorAll("tbody tr")].some(row => !row.querySelector("th[scope=row],th[scope=rowgroup]"))) faults.push("T2 row");
  }
  const result = await (window as unknown as { axe: typeof axe }).axe.run(document);
  for (const v of result.violations) faults.push(`axe ${v.id} ${v.nodes.length}`);
  return { faults, text: document.body.innerText, heading: all("h1")[0]?.innerText,
    links: all("a[href]").map(a => [a.getAttribute("href")!, a.querySelector(".l")?.textContent ?? a.innerText] as const) };
}

// A real piece of each page, independent of the heading and of how long a read takes.
const pages: Record<string, string> = {
  "/": "Ask Theo", "/threads/thread-dinner": "Sunday hikers", "/sign-in": "Someone in the group",
  "/sign-in/issuer/login": "Begin again", "/approve": "command line", "/set-up": "Make a passkey",
  "/privacy": "What Nora keeps", "/terms": "Last changed", "/circle": "Theo", "/graph": "Football",
  "/people/person-theo": "At Home", "/rooms/room-hikers": "On Signal", "/pictures": "From posts",
  "/nora": "Talk with her", "/music": "Paper Boats", "/documents": "Boiler repair", "/documents?tab=files": "peak-trail",
  "/documents/doc-boiler": "Print", "/artifacts/file-trail": "182 kB", "/files/came-0": "96 kB",
  "/you": "What Nora believes", "/settings": "Light or dark", "/api": ".swagger-ui .opblock-tag",
  "/status": "WhatsApp", "/missing": "Go to Threads", "/panel": "table",
  "/panel/people": "Theo", "/panel/rooms": "Sunday hikers", "/panel/connections": "Telegram",
  "/panel/behaviour": "Effort", "/panel/activity": "Reflection", "/panel/usage": "hearer/2",
  "/panel/health": "WhatsApp", "/panel/instance": "Theo", "/panel/set-up": "Your own chat account",
  "/panel/rooms/new": "Add a room", "/panel/rooms/new-group": "Add a group",
};
const items: Record<string, string> = {
  "/panel/people/person-theo": "Theo", "/panel/rooms/place-friends": "Sunday hikers", "/panel/rooms/room-hikers": "Signal",
  "/panel/connections/telegram": "Telegram", "/panel/behaviour/llm.reasoning_effort": "Effort",
  "/panel/usage/hearer%2F2": "hearer/2", "/panel/set-up/own_account": "Your own chat account",
  ["/panel/activity/pass-wake%3A" + "1".padStart(64, "0")]: "talker-large",
  ["/panel/activity/change-" + "1".padStart(32, "0")]: "Medium",
};
async function open(page: Page, path: string, ready: string) {
  await page.goto(path);
  await page.addStyleTag({content:"*{animation:none!important;transition:none!important}"});
  const marker = ready.startsWith(".") || ready === "table" ? page.locator(ready) : page.getByText(ready, { exact: false });
  await marker.first().waitFor({state:"attached",timeout:30000}).catch(async () => {
    throw Error(path + " missing " + ready + " " + (await page.locator("body").innerText()).slice(0,500));
  });
  await page.evaluate('import("/src/shell/calm.ts").then(m => m.calmed())');
  await page.evaluate('import("/src/shell/ahead.ts").then(m => window.reads = () => m.opened.get()?.isFetching() ?? 0)');
  if (await page.locator(".frame").count()) {
    await page.locator(".convo .log").waitFor({ state: "attached" });
    if (path.startsWith("/panel") && page.viewportSize()?.width === 1440) await page.locator(".cp-menu a, .rail a").first().waitFor({ state: "attached" });
  }
  await page.waitForFunction("window.reads() === 0");
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

type Sample = {
  passes: { id: string; occasion: string; tools: string[]; trace_id: string; uses: string[] }[];
  changes: { id: string; by?: { name: string } }[];
  acts: string[]; prices: string[]; usage: string[]; count: string;
};
function shapes(sample: Sample) {
  const issues = new Set<string>();
  const hex = /^[a-f0-9]{32}$/;
  for (const row of sample.passes) {
    const pattern = row.occasion === "review" ? /^review:[a-f0-9]{32}$/ : /^wake:[a-f0-9]{64}$/;
    if (!pattern.test(row.id) || !hex.test(row.trace_id)) issues.add("pass");
    for (const tool of [...row.tools, ...row.uses]) if (!core.includes(tool)) issues.add("tool");
    if (row.tools.join() !== [...new Set(row.uses)].join()) issues.add("detail");
  }
  if (!sample.passes.some(p => p.tools.includes("graph_read"))) issues.add("graph");
  if (!sample.acts.length || sample.acts.some(id => !hex.test(id))) issues.add("act");
  if (sample.changes.some(row => !hex.test(row.id))) issues.add("change");
  if (!sample.changes.some(row => /^[a-z]{40}$/i.test(row.by?.name ?? ""))) issues.add("name");
  if (!sample.prices.some(id => /^[^/]+\/[^/]+$/.test(id))) issues.add("model");
  if (sample.count !== "14" || !sample.usage.length || sample.usage.some(id => !sample.prices.includes(id.slice(9)) || !id.startsWith("14/model/"))) issues.add("usage");
  return [...issues];
}

// Read every page of the same sample modules as the app, including the detail of each pass.
const readSample = `import("/src/api/sample/panel.ts").then(m => {
  function all(read) {
    let cursor = null;
    const seen = new Set(), rows = [];
    do {
      const page = read({}, cursor);
      if (seen.has(cursor)) throw Error("Repeated cursor");
      seen.add(cursor);
      rows.push(...page.items);
      cursor = page.next_cursor;
    } while (cursor);
    return rows;
  }
  return {
    passes: all(m.passes).map(p => ({ ...p, uses: m.pass(p.id).uses.map(u => u.tool) })),
    changes: m.changed(null).items, acts: all(m.acts).map(a => a.id),
    prices: m.prices().items.map(p => p.id), count: m.counts(14).id,
    usage: m.usage(14,"model").items.map(u => u.id)
  };
})`;

function naming(path: string, result: Awaited<ReturnType<typeof inspect>>) {
  const expected = names[(path === "/status" ? "/health" : path) as keyof typeof names];
  if (!expected) return [];
  const [title, api] = expected;
  if (api) expect(contract["/v1/" + api]).toBeDefined();
  return [
    ...(result.heading === title ? [] : ["A5 heading"]),
    ...(result.links.some(([to, label]) => to === path && label === title) ? [] : ["A5 menu"]),
  ];
}

function catalogue() {
  const found: string[] = [];
  for (const [lang, general, control, health, instance, again] of [
    ["en", en, panel, "Health", "This Nora", "Connect again"],
    ["hk", hant, traditional, "運作狀況", "這個 Nora", "重新連接"],
    ["cn", hans, simplified, "运行状况", "这个 Nora", "重新连接"],
  ] as const) {
    for (const [area, dict] of [["app", general], ["panel", control]] as const) {
      for (const [key, value] of Object.entries(dict)) {
        for (const fault of words(value.replace("个人主页", ""))) found.push(`${area}.${lang} ${key} ${fault}`);
      }
    }
    if (general["nav.status"] !== health) found.push(`app.${lang} W2 Health`);
    if (control["page.health"] !== health) found.push(`panel.${lang} W2 Health`);
    if (control["page.instance"] !== instance) found.push(`panel.${lang} W2 This Nora`);
    if (control["con.do.sign"] !== again) found.push(`panel.${lang} W2 Connect again`);
  }
  return found;
}

const keyOf = (path: string) => path.replace(/activity\/(pass|change)-.*/, "activity/$1");
const desktop = { width: 1440, height: 900 }, phone = { width: 390, height: 844 };

async function walk(page: Page) {
  const found = catalogue();
  for (const [path, ready] of Object.entries({ ...pages, ...items })) {
    console.log(path); await open(page, path, ready);
    const result = await page.evaluate(inspect);
    const faults = [...result.faults, ...words(result.text), ...naming(path, result)];
    if (path in items || /^\/(people|rooms|artifacts|files|documents|threads)\//.test(path)) faults.push(...address(path, page.url()));
    for (const [href] of result.links) {
      if (/^\/panel\/people\?who=/.test(href)) faults.push("A4 who");
      if (/^\/panel\/usage\//.test(href)) faults.push("A1 prices");
      if (/^\/panel\/[^/]+\/[^/]+/.test(href)) {
        for (const issue of address(href, href)) faults.push(issue + " link " + href.split("/")[2]);
      }
    }
    found.push(...new Set(faults.map(f => keyOf(path) + " " + f)));
  }
  const routes = await page.evaluate<string[]>('import("/src/router.tsx").then(m => Object.keys(m.router.routesByPath))');
  for (const route of routes) if (!allowed(route)) found.push("A1 " + route);
  for (const name of PAGES) expect(pages[name === "overview" ? "/panel" : "/panel/" + name]).toBeDefined();
  const redirects = await page.evaluate('import("/src/shell/moved.ts").then(m => [m.moved("/status"),m.moved("/artifacts/file-trail")])') as (string|null)[];
  if (redirects[0] !== "/health") found.push("A5 /status");
  if (redirects[1] !== "/files/file-trail") found.push("A5 /artifacts");
  await page.setViewportSize(phone);
  for (const [path, ready] of Object.entries({ ...pages, ...items })) {
    if (!(path in items) && !/^\/(people|rooms|artifacts|files|documents|threads)\//.test(path)) continue;
    console.log(path); await open(page, path, ready);
    for (const fault of address(path, page.url())) if (fault !== "A2") found.push(keyOf(path) + " phone " + fault);
  }
  await open(page, "/panel/activity?outcome=failed", ".cp-lines a");
  const links = await page.locator("main a[href*='/activity/']").evaluateAll(a => a.map(e => e.getAttribute("href")!));
  expect(links.length).toBeGreaterThan(0);
  if (links.some(link => link.includes("?"))) found.push("A4 filtered activity");
  await page.setViewportSize(desktop);
  await page.evaluate(() => sessionStorage.setItem("nora.sample", "unread"));
  await open(page, "/documents", "Try again");
  found.push(...(await page.evaluate(inspect)).faults.map(f => "unread " + f));
  return found.sort();
}

// Exercise the real detail with every native tool in its uses. A raw identifier, a
// blank or the same fallback for two tools cannot stand for a translated name.
async function toolNames(page: Page) {
  const missing: string[] = [];
  for (const [lang, dict] of [["en", panel], ["zh-Hant-HK", traditional], ["zh-Hans", simplified]] as const) {
    await page.evaluate(lang => {
      sessionStorage.removeItem("nora.sample");
      localStorage.setItem("nora.language", lang);
    }, lang);
    await page.goto("/panel/activity");
    await page.locator(".cp-row").first().waitFor();
    await page.evaluate(`Promise.all([import("/src/api/sample/panel.ts"), import("/src/router.tsx")]).then(([m, {router}]) => {
      const first = m.passes({}, null).items[0];
      first.tools.splice(0, first.tools.length, ...${JSON.stringify(core)});
      if (m.pass(first.id).uses.length !== ${core.length}) throw Error("tool fixture did not reach detail");
      return router.navigate({href: "/panel/activity/pass-" + encodeURIComponent(first.id)});
    })`);
    await page.locator(".cp-order li").nth(core.length - 1).waitFor({ state: "attached" });
    const prefix = dict["deed.used"].split("{tool}")[0]!;
    const steps = (await page.locator(".cp-order li > svg + span").allTextContents()).filter(s => s.startsWith(prefix)).map(s => s.slice(prefix.length).trim());
    expect(steps).toHaveLength(core.length);
    for (const [i, name] of steps.entries()) {
      if (!name || core.includes(name) || steps.indexOf(name) !== i || (lang !== "en" && !/\p{Script=Han}/u.test(name))) missing.push(lang + "/" + core[i]);
    }
  }
  return missing;
}

test("the sample follows the web conventions", async () => {
  const server = await createServer({ define: { "import.meta.env.VITE_NORA_DATA": '"sample"' }, server: { port: 0, hmr: false } });
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    await server.listen();
    const page = await browser.newPage({ baseURL: server.resolvedUrls!.local[0]!, locale: "en", reducedMotion: "reduce", viewport: desktop });
    await page.clock.setFixedTime(new Date("2026-12-24T14:06:00Z"));
    await page.addInitScript({ content: source });
    await open(page, "/", "Ask Theo");
    const sample = await page.evaluate<Sample>(readSample);
    expect(shapes(sample)).toEqual([]);
    const found = await walk(page);
    console.log("RESULT",JSON.stringify(found));
    console.log("TOOLS", (await toolNames(page)).length);
  } finally {
    await browser.close();
    await server.close();
  }
}, 120_000);
