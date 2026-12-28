// @vitest-environment node
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import type axe from "axe-core";
import { chromium, type Browser, type Page } from "playwright-core";
import { createServer, type ViteDevServer } from "vite";
import { afterAll, beforeAll, expect, test } from "vitest";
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
  const pathname = path.split("?")[0]!;
  const id = pathname.split("/").at(-1)!;
  return [
    ...(!/^\/[a-z0-9/-]+$/.test(pathname) || pathname.split("/").length !== (pathname.startsWith("/panel/") ? 4 : 3) || !id || /^(pass-|change-|wake-)|^[a-f0-9]{32}$/.test(id) ? ["A2"] : []),
    ...(url.pathname !== pathname ? ["A3"] : []),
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
  await page.addStyleTag({ content: "*{animation:none!important;transition:none!important}" });
  const marker = ready.startsWith(".") || ready === "table" ? page.locator(ready) : page.getByText(ready, { exact: false });
  await marker.first().waitFor({ state: "attached" }).catch(async () => {
    throw Error(path + " missing " + ready + " " + (await page.locator("body").innerText()).slice(0,500));
  });
  if (page.viewportSize()?.width === 390) return;
  await page.evaluate('import("/src/shell/calm.ts").then(m => m.calmed())');
  await page.evaluate('import("/src/shell/ahead.ts").then(m => { window.reads = () => m.opened.get()?.isFetching() ?? 0 })');
  if (await page.locator(".frame").count()) {
    await page.locator(".convo .log").waitFor({ state: "attached" });
    if (path.startsWith("/panel")) await page.locator(".cp-menu a, .rail a").first().waitFor({ state: "attached" });
  }
  await page.waitForFunction("window.reads() === 0");
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

type Sample = {
  paths: Record<"pass" | "change" | "price", string[]>;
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
  // Standalone acts have no API route yet. Only their identity within the sample is testable.
  if (!sample.acts.length || sample.acts.includes("") || new Set(sample.acts).size !== sample.acts.length) issues.add("act");
  if (sample.changes.some(row => !hex.test(row.id))) issues.add("change");
  if (!sample.changes.some(row => /^[a-z]{40}$/i.test(row.by?.name ?? ""))) issues.add("name");
  if (!sample.prices.some(id => /^[^/]+\/[^/]+$/.test(id))) issues.add("model");
  if (sample.count !== "14" || !sample.usage.length || sample.usage.some(id => !sample.prices.includes(id.slice(9)) || !id.startsWith("14/model/"))) issues.add("usage");
  return [...issues];
}

// Read every page of the same sample modules as the app, including the detail of each pass.
const readSample = `Promise.all([import("/src/api/sample/panel.ts"), import("/src/panel/Activity.tsx"),
  import("/src/panel/Price.tsx")]).then(([m, activity, price]) => {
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
  const passes = all(m.passes), changes = all((_, cursor) => m.changed(cursor)), prices = m.prices().items;
  return {
    paths: {
      pass: passes.map(({id}) => activity.addressOfDeed({what:"pass", id})),
      change: changes.map(({id}) => activity.addressOfDeed({what:"change", id})),
      price: prices.map(({id}) => price.addressOfPrice(id)),
    },
    passes: passes.map(p => ({ ...p, uses: m.pass(p.id).uses.map(u => u.tool) })),
    changes, acts: all(m.acts).map(a => a.id),
    prices: prices.map(p => p.id), count: m.counts(14).id,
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

// Negative controls use the same readers as the sweep. Check the individual
// failure, so an unrelated axe finding cannot make a broken guard look useful.
async function prove(page: Page, sample: Sample) {
  await page.setContent(`<html lang="en"><title>Example</title><body>
    <main><h1>This instance</h1><h1 aria-hidden="true">Pass</h1>
    <a href="/panel/instance">This instance</a><a href="/edit/$id">Edit</a>
    <a href="/panel/activity/pass-wake%3Aab">Pass</a>
    <a href="/panel/people">Rewritten</a><a href="/panel/people/ab?who=ab">Filtered</a>
    <button class="cp-by">Sort by name</button><button></button>
    <table><thead><tr><td>Group</td></tr></thead><tbody><tr><td>graph_read</td></tr></tbody></table>
    </main></body></html>`);
  const broken = await page.evaluate(inspect);
  expect(allowed(broken.links[1]![0])).toBe(false);
  expect(address(broken.links[2]![0], broken.links[2]![0])).toEqual(["A2"]);
  expect(address("/panel/people/ab", broken.links[3]![0])).toEqual(["A3"]);
  expect(address("/panel/people/ab", broken.links[4]![0])).toEqual(["A4"]);
  expect(naming("/panel/instance", broken)).toEqual(["A5 heading", "A5 menu"]);
  expect(words(broken.text)).toEqual(expect.arrayContaining(["W1 graph_read", "W2 this instance"]));
  expect(broken.faults).toEqual(expect.arrayContaining(["S7 h1=2", "T2 hidden", "T2 sort", "T2 caption", "T2 column", "T2 row", "axe button-name 1"]));
  await page.locator("main").evaluate(e => e.replaceWith(...e.childNodes));
  expect((await page.evaluate(inspect)).faults).toContain("S7 main=0");
  const bad = structuredClone(sample);
  Object.assign(bad.passes[0]!, { id: "0-0", tools: ["Places"] });
  bad.changes = [{ id: "c1", by: { name: "Theo" } }];
  bad.prices = ["model"];
  bad.acts = ["same", "same"];
  expect(shapes(bad)).toEqual(expect.arrayContaining(["pass", "tool", "change", "name", "model", "act"]));
}

// Keep this snapshot independent of the live catalogue so a new untranslated tool fails.
const unnamed = ["clock_read", "math_run", "route_search", "location_read", "place_read", "place_list", "location_query", "routine_read", "activity_read", "activity_query", "transcript_search", "transcript_read", "room_list", "poll_list", "poll_read", "poll_create", "poll_vote", "observation_query", "social_read", "member_list", "member_search", "member_update", "recognition_cancel", "graph_read", "graph_search", "graph_commit", "media_fetch", "file_fetch", "image_create", "video_create", "media_search", "web_search", "web_fetch", "social_fetch", "social_search", "social_engage", "social_relation", "music_play", "music_cancel", "music_update", "music_read", "graph_dispute", "computer_run", "computer_read", "computer_write", "computer_edit", "computer_export", "computer_import", "computer_session_list", "web_browse", "computer_capture", "computer_cancel", "document_publish", "document_read", "document_list", "document_revise", "document_set_status", "subagent_create", "subagent_list", "subagent_read", "subagent_cancel", "checkpoint_update", "version_list", "version_read", "message_send", "gif_search", "draft_create", "offer_create", "tool_load", "skills"];
// Each row names the part that owns the repair, the page or catalogue and its
// exact findings. Delete repaired entries. Never add a regression here.
const remaining: [number, string, string[]][] = [
  [1, "W1", ["en", "zh-Hant-HK", "zh-Hans"].flatMap(lang => unnamed.map(id => lang + "/" + id))],
  [1, "/panel/activity", ["A2 link activity", "T2 hidden"]],
  [1, "generated", ["pass A2", "change A2"]],
  [1, "/panel/activity/pass", ["W1 graph_read"]],
  [1, "A4", ["filtered activity"]],
  [1, "app.en", ["manage.nora.job.remembering W2 remembering"]],
  [1, "panel.cn", ["did.woken.review W2 定期的回顾", "job.reviewing W2 定期回顾"]],
  [1, "panel.en", ["did.woken.review W2 her regular look back", "job.reviewing W2 her regular look back"]],
  [1, "panel.hk", ["did.woken.review W2 定期的回顧", "job.reviewing W2 定期回顧"]],
  [1, "/panel", ["A2 link activity"]],
  [2, "/panel", ["T2 caption"]],
  [2, "/panel/health", ["W2 pair"]],
  [2, "/status", ["A5 heading", "A5 menu", "W2 pair", "axe label-content-name-mismatch 2"]],
  [2, "A1", ["/status"]],
  [2, "A5", ["/status"]],
  [2, "app.cn", ["W2 Health"]],
  [2, "app.en", ["W2 Health", "status.reason.signed_out W2 pair"]],
  [2, "app.hk", ["W2 Health"]],
  [4, "/panel/connections", ["A2 link connections", "T2 hidden", "T2 sort"]],
  [4, "/panel/rooms", ["T2 sort"]],
  [4, "/panel/rooms/new", ["W1 unit"]],
  [4, "panel.cn", ["W2 Connect again", "con.do.relink W2 重新关联手机"]],
  [4, "panel.en", ["W2 Connect again", "con.do.relink W2 link the phone again"]],
  [4, "panel.hk", ["W2 Connect again", "con.do.relink W2 重新連結手機"]],
  [5, "/panel/usage", ["A1 prices", "A2 link usage", "T2 caption"]],
  [5, "generated", ["price A2"]],
  [5, "/panel/usage/hearer%2F2", ["T2 caption"]],
  [6, "/panel/activity/change", ["A2 link behaviour"]],
  [6, "/panel/behaviour", ["axe color-contrast 1"]],
  [6, "/panel/behaviour/llm.reasoning_effort", ["axe color-contrast 1"]],
  [6, "/panel/instance", ["A4 who"]],
  [6, "/panel/people", ["T2 caption", "T2 column"]],
  [6, "/panel/people/person-theo", ["A3", "A4", "T2 caption", "T2 column", "T2 row"]],
  [7, "/", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/api", ["S7 h1=2", "S7 main=2", "W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2", "axe landmark-main-is-top-level 1", "axe landmark-no-duplicate-main 1", "axe landmark-unique 1"]],
  [7, "/approve", ["S7 main=0", "axe landmark-one-main 1", "axe region 7"]],
  [7, "/artifacts/file-trail", ["W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/circle", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/documents", ["S7 h1=5", "T2 caption", "T2 row", "W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/documents/doc-boiler", ["T2 caption", "T2 row", "W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/documents?tab=files", ["W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/files/came-0", ["W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/graph", ["W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/missing", ["W2 the portal", "axe heading-order 1", "axe label-content-name-mismatch 2"]],
  [7, "/music", ["W2 the portal", "axe label-content-name-mismatch 4"]],
  [7, "/nora", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/panel", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/activity", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/activity/change", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/activity/pass", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/behaviour", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/behaviour/llm.reasoning_effort", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/connections", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/connections/telegram", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/health", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/instance", ["A5 heading", "A5 menu", "W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/people", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/people/person-theo", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/rooms", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/rooms/new", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/rooms/new-group", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/rooms/place-friends", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/rooms/room-hikers", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/set-up", ["A2 link set-up", "W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/set-up/own_account", ["A2 link set-up", "W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/usage", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/panel/usage/hearer%2F2", ["W1 instance", "W2 the portal", "W2 this instance", "axe region 3"]],
  [7, "/people/person-theo", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/pictures", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/privacy", ["W2 the operator", "W2 this app"]],
  [7, "/rooms/room-hikers", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/settings", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/sign-in/issuer/login", ["S7 h1=0", "axe page-has-heading-one 1"]],
  [7, "/status", ["W2 the portal"]],
  [7, "/terms", ["W2 the operator"]],
  [7, "/threads/thread-dinner", ["W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "/you", ["W1 occasions", "W2 the portal", "axe label-content-name-mismatch 2"]],
  [7, "A1", ["/artifacts/$id"]],
  [7, "A5", ["/artifacts"]],
  [7, "app.cn", ["api.lede W2 这个网站", "manage.privatelyNote W2 这个网站", "manage.privatelyOwn W2 这个网站", "manage.shownNote W2 这个网站", "manage.sure.shown W2 这个网站", "platform.portal W2 这个网站", "privacy.keepsText W2 这个网站", "privacy.leavesText W2 这个网站", "privacy.leavesText W2 这个网站", "settings.languageNote W2 这个网站", "settings.lede W2 这个网站", "settings.notifyRefused W2 这个网站", "talk.where W2 这个网站"]],
  [7, "app.en", ["api.lede W2 the portal", "manage.privatelyNote W2 the portal", "manage.privatelyOwn W2 the portal", "manage.shownNote W2 the portal", "manage.sure.shown W2 the portal", "platform.portal W2 the portal", "privacy.facesText W2 the operator", "privacy.facesText W2 the operator", "privacy.facesText W2 the operator", "privacy.heldText W2 the operator", "privacy.heldText W2 the operator", "privacy.keepsText W2 this app", "privacy.leavesText W2 the operator", "privacy.leavesText W2 this app", "privacy.whoText W2 the operator", "settings.languageNote W2 the portal", "settings.lede W2 the portal", "status.means.sign_in W2 the portal", "talk.voiceDenied W2 the portal", "talk.where W2 the portal", "terms.p1 W2 the operator", "terms.p3 W2 the operator", "who.away W2 the portal", "who.waking W1 wake", "you.may.management.claim_account W1 claim"]],
  [7, "app.hk", ["api.lede W2 這個網站", "manage.privatelyNote W2 這個網站", "manage.privatelyOwn W2 這個網站", "manage.shownNote W2 這個網站", "manage.sure.shown W2 這個網站", "platform.portal W2 這個網站", "privacy.keepsText W2 這個網站", "privacy.leavesText W2 這個網站", "privacy.leavesText W2 這個網站", "settings.languageNote W2 這個網站", "settings.lede W2 這個網站", "settings.notifyRefused W2 這個網站", "talk.where W2 這個網站"]],
  [7, "panel.cn", ["back W2 主页", "give.look W2 这个网站"]],
  [7, "panel.en", ["W2 This Nora", "back W2 the portal", "page.instance W1 instance", "page.instance W2 this instance"]],
  [7, "panel.hk", ["back W2 主頁", "give.look W2 這個網站"]],
];

// The whole list is compared in both directions. A new fault and a repair
// still listed here both change the result. Keep duplicate occurrences.
function difference(actual: string[], expected: string[]) {
  const counts = new Map<string, number>();
  for (const key of actual) counts.set(key, (counts.get(key) ?? 0) + 1);
  for (const key of expected) counts.set(key, (counts.get(key) ?? 0) - 1);
  return Object.fromEntries([...counts].filter(([, n]) => n));
}

const found: string[] = [];
let server: ViteDevServer, browser: Browser, page: Page;
beforeAll(async () => {
  server = await createServer({ define: { "import.meta.env.VITE_NORA_DATA": '"sample"' }, server: { port: 0, hmr: false } });
  await server.listen();
  browser = await chromium.launch({ channel: "chrome" });
  page = await browser.newPage({ baseURL: server.resolvedUrls!.local[0]!, locale: "en", reducedMotion: "reduce", viewport: desktop });
  await page.clock.setFixedTime(new Date("2026-12-24T14:06:00Z"));
  await page.addInitScript({ content: source });
});
afterAll(async () => {
  await browser?.close();
  await server?.close();
});

test("broken pages expose the intended rule and the list rejects both kinds of drift", async () => {
  await open(page, "/", "Ask Theo");
  const sample = await page.evaluate<Sample>(readSample);
  expect(shapes(sample)).toEqual([]);
  for (const [kind, paths] of Object.entries(sample.paths)) {
    expect(paths.length).toBeGreaterThan(0);
    expect(new Set(paths).size).toBe(paths.length);
    for (const fault of new Set(paths.flatMap(path => address(path, path)))) found.push("generated " + kind + " " + fault);
  }
  await page.goto("about:blank");
  await prove(page, sample);
  expect(difference(["new"], ["fixed"])).toEqual({ new: 1, fixed: -1 });
});

test("A1, A5 and W2 across routes, old links and the three catalogues", async () => {
  await open(page, "/", "Ask Theo");
  found.push(...catalogue());
  const routes = await page.evaluate<string[]>('import("/src/router.tsx").then(m => Object.keys(m.router.routesByPath))');
  for (const route of routes) if (!allowed(route)) found.push("A1 " + route);
  for (const name of PAGES) expect(pages[name === "overview" ? "/panel" : "/panel/" + name]).toBeDefined();
  const redirects = await page.evaluate('import("/src/shell/moved.ts").then(m => [m.moved("/status"),m.moved("/artifacts/file-trail")])') as (string|null)[];
  if (redirects[0] !== "/health") found.push("A5 /status");
  if (redirects[1] !== "/files/file-trail") found.push("A5 /artifacts");
});

const allPages = Object.entries({ ...pages, ...items });
const isItem = (path: string) => path in items || /^\/(people|rooms|artifacts|files|documents|threads)\//.test(path);

test.each(allPages)("desktop page and axe at %s", async (path, ready) => {
  await open(page, path, ready);
  const result = await page.evaluate(inspect);
  const faults = [...result.faults, ...words(result.text), ...naming(path, result)];
  if (isItem(path)) faults.push(...address(path, page.url()).filter(f => f !== "A2"));
  for (const [href] of result.links) {
    if (/^\/panel\/people\?who=/.test(href)) faults.push("A4 who");
    if (/^\/panel\/usage\//.test(href)) {
      expect(contract["/v1/management/prices"]).toBeDefined();
      faults.push("A1 prices");
    }
    if (/^\/panel\/[^/]+\/[^/]+/.test(href) && !href.startsWith("/panel/rooms/new?")) {
      for (const issue of address(href, href)) faults.push(issue + " link " + href.split("/")[2]);
    }
  }
  found.push(...new Set(faults.map(f => keyOf(path) + " " + f)));
});

test.each(allPages.filter(([path]) => isItem(path)))("phone item address at %s", async (path, ready) => {
  await page.setViewportSize(phone);
  await open(page, path, ready);
  for (const fault of address(path, page.url())) if (fault !== "A2") found.push(keyOf(path) + " phone " + fault);
});

test("A4 opening a filtered result keeps the query on the list", async () => {
  await page.setViewportSize(phone);
  await open(page, "/panel/activity?outcome=failed", ".cp-lines a");
  const links = await page.locator("main a[href*='/activity/']").evaluateAll(a => a.map(e => e.getAttribute("href")!));
  expect(links.length).toBeGreaterThan(0);
  if (links.some(link => link.includes("?"))) found.push("A4 filtered activity");
});

test("S7 and axe when a page cannot be read", async () => {
  await page.setViewportSize(desktop);
  await page.evaluate(() => sessionStorage.setItem("nora.sample", "unread"));
  await open(page, "/documents", "Try again");
  found.push(...(await page.evaluate(inspect)).faults.map(f => "unread " + f));
});

test("W1 every native tool in all three languages", async () => {
  found.push(...(await toolNames(page)).map(t => "W1 " + t));
});

test("no new findings (+) and no obsolete exceptions (-)", () => {
  const expected = remaining.flatMap(([, where, faults]) => faults.map(f => where + " " + f));
  expect(difference(found, expected)).toEqual({});
});
