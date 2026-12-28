// The conventions of docs/design/web/conventions.md over the sample; what is broken today is in ./conventions.red.ts.
// No speed counts: code is loaded before the tests, time is theirs, and a page is judged once read and still.
// No page is laid out, so what only a browser can measure (contrast, size, what covers what) is not judged.
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, test, vi } from "vitest";
import { RED } from "./conventions.red";

const DESKTOP = 1440, PHONE = 390;
/** A screen of a given width, as far as the app asks about one. */
const screen = vi.hoisted(() => {
  const at = { width: 1440 };
  const is = (what: string, given = "") =>
    what === "min-width" ? at.width >= parseInt(given) : what === "max-width" ? at.width <= parseInt(given)
      : what === "prefers-reduced-motion" ? given === "reduce" : what === "hover" ? (given === "hover") === at.width >= 1100 : what === "min-height";
  const install = () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ media: query, matches: query.split(",").some((one) => [...one.matchAll(/\(([\w-]+)(?::\s*([^)]+))?\)/g)].every(([, what, given]) => is(what!, given))), addEventListener() {}, removeEventListener() {} }));
    vi.stubGlobal("innerWidth", at.width);
    vi.stubGlobal("scrollTo", () => {});
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
    vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } unobserve() {} disconnect() {} });
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
    HTMLCanvasElement.prototype.getContext = () => null;
  };
  install();
  return { at, install };
});
// Within a test the code is then only run, however long it took to make ready.
import.meta.glob(["./**/*.tsx", "!./**/*.test.tsx", "!./main.tsx", "!./panel/inTest.tsx"], { eager: true });

/* what is refused */

const read = (file: string) => readFileSync(join(import.meta.dirname, file), "utf8");
/** The names of Nora's own tools, as she serves them. */
const TOOLS = [...read("../../nora/agent/catalog/entries/__init__.py").split("_KEY_ORDER = [")[1]!.split("]")[0]!.matchAll(/"(\w+)"/g)].map((m) => m[1]!).concat("graph_propose");
/** Every other name of the code that her contract lets her serve. */
const enums = (of: unknown): string[] => (of && typeof of === "object" ? Object.entries(of).flatMap(([key, v]) => (key === "enum" ? (v as unknown[]).filter((x): x is string => typeof x === "string") : enums(v))) : []);
const CODES = [...new Set([...TOOLS, ...enums(JSON.parse(read("../contract/v1.json")))].filter((name) => name.includes("_")))];

type Refused = [rule: "W1" | "W2", word: RegExp][];
/** Wherever it stands: what the code calls things, and each word that lost to another. */
const ANYWHERE: Refused = [
  ["W1", /\b(?:units?|instances?|credentials?|rosters?|wakes?(?! up))\b/gi],
  ["W1", new RegExp(String.raw`\b(?:${CODES.join("|")})\b`, "g")],
  ["W1", /\b[0-9a-f]{32,}\b/g],
  ["W2", /(?<!CSDI )\b(?:portal|this app|operator|pair(?:ed|ing)?|link the phone again|her regular look back)\b/gi],
  ["W2", /\bon Status\b|「狀態」|“状态”/g],
  ["W2", /主頁|(?<!个人)主页|這個網站|这个网站|營運者|运营者|重新配對|重新配对|重新連結|重新关联|定期回顧|定期回顾/g],
];
/** In our own words alone: what she holds of somebody may well have them, as people do. */
const OURS: Refused = [...ANYWHERE, ["W1", /\b(?:pass|passes|claims?|occasions?|[a-z]+(?:_[a-z]+)+)\b/gi]];
const refused = (words: Refused, text: string) => [...new Set(words.flatMap(([rule, word]) => (text.match(word) ?? []).map((found) => `${rule} "${found.toLowerCase()}"`)))];

/* the red list */

const listed = new Set(Object.values(RED).flat());
const seen = new Set<string>();
/** Holds what was found against the list: nothing that is not on it. */
function judge(faults: string[]) {
  faults.forEach((fault) => seen.add(fault));
  expect([...new Set(faults)].filter((fault) => !listed.has(fault)).sort(), "not in conventions.red.ts").toEqual([]);
}

/* a page of the sample */

let root: Root | undefined;
type Opened = { width?: number; answers?: "unread"; language?: string; sample?: Record<string, unknown> };
/** Everything but the menu and the conversation, which stand around every page. */
const pageText = () => [...document.body.querySelectorAll("*")].filter((el) => !el.closest(".rail, .convo, script, style")).flatMap((el) => [...el.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent)).join("\n");
/** Opens an address of the app from its real router, and waits until `shows` is there and the page stands still. */
async function open(path: string, shows: string, { width = DESKTOP, answers, language, sample }: Opened = {}) {
  vi.resetModules();
  screen.at.width = width;
  screen.install();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "requestAnimationFrame", "cancelAnimationFrame", "Date"] });
  vi.setSystemTime(new Date(2026, 11, 24, 14, 6));
  localStorage.clear();
  sessionStorage.clear();
  if (answers) sessionStorage.setItem("nora.sample", answers);
  if (language) localStorage.setItem("nora.language", language);
  if (sample) vi.doMock("./api/sample/panel", async (real) => ({ ...(await real<object>()), ...sample }));
  history.replaceState(null, "", path);
  const [{ router }, { RouterProvider }, { newCache }, { opened }, { calm }, i18n] = await Promise.all([import("./router"), import("@tanstack/react-router"), import("./api/cache"), import("./shell/ahead"), import("./shell/calm"), import("./i18n")]);
  await i18n.learn(i18n.language.get());
  const client = newCache(), box = document.createElement("div");
  document.body.append(box);
  root = createRoot(box);
  await act(async () => root!.render(createElement(QueryClientProvider, { client }, createElement(RouterProvider, { router }))));
  const drawn = () => {
    const frame = document.querySelector(".frame");
    return client.isFetching() + (opened.get()?.isFetching() ?? 0) === 0 && (!frame || (calm.get() && !!document.querySelector(".convo > *")))
      && !document.querySelector("[data-slot=skeleton], .tacked") && pageText().includes(shows);
  };
  // Two seconds of the test's own time in which nothing but a figure changes. A clock on a page changes its figures for ever.
  let was = "";
  for (let turn = 0, still = 0; still < 20; turn++) {
    if (turn === 400) throw new Error(`${path} never showed "${shows}" and stood still:\n${pageText().slice(0, 600)}`);
    await act(async () => { await vi.dynamicImportSettled(); await vi.advanceTimersByTimeAsync(100); });
    const now = document.body.innerHTML.replace(/\d+(?:\.\d+)?/g, "0");
    still = now === was && drawn() ? still + 1 : 0;
    was = now;
  }
}
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  document.body.replaceChildren();
  vi.doUnmock("./api/sample/panel");
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/* what a page is held to */

const all = (selector: string) => [...document.querySelectorAll<HTMLElement>(selector)];
/** Where on the screen something is: the page's own address, or what stands around every page. */
const where = (el: Element | null, address: string) => (el?.closest(".rail") ? (address.startsWith("/panel") ? "panel menu" : "menu") : el?.closest(".convo") ? "conversation" : address);

/** One thing has one page, so an address of one thing. */
const ITEM = /^\/(?:(?:threads|people|rooms|documents|files|artifacts)|panel\/[\w-]+)\/[^/]+$/;
/** What the addresses on a page break. */
function links(): string[] {
  return all("a[href^='/']").flatMap((a) => {
    const { pathname, searchParams } = new URL(a.getAttribute("href")!, location.origin), kind = pathname.replace(/[^/]+$/, "*");
    // A query says which of a document's versions is read, and never which thing it is.
    for (const fine of ["version", "slide"]) searchParams.delete(fine);
    if (pathname.startsWith("/panel/") && searchParams.has("who")) return [`links | A4 ${pathname}?who=`];
    if (!ITEM.test(pathname) || /^\/panel\/rooms\/new(-group)?$/.test(pathname)) return [];
    return [
      ...(!/^[a-z0-9/-]+$/.test(pathname) || /\/(?:pass|change|wake|review)-|[0-9a-f]{40}/.test(pathname) ? [`links | A2 ${kind}`] : []),
      ...(pathname.startsWith("/panel/usage/") ? [`links | A1 ${kind}`] : []),
      ...(searchParams.size ? [`links | A4 ${kind}?`] : []),
    ];
  });
}

/** A table is a table: named, its headings heard, and sorted from its headings. */
function tables(address: string): string[] {
  const faults: [Element, string][] = [];
  for (const el of all(":is(th,h1,h2,h3,h4,h5,h6,[role=columnheader],.cp-heads)[aria-hidden=true], .cp-named [aria-hidden=true]:not(svg)")) faults.push([el, "T2 a heading that is not heard"]);
  for (const el of all(".cp-heads, .cp-named, [role=table]:not(table), [role=row]:not(tr), [role=columnheader]:not(th)")) faults.push([el, "T2 a table that is no table"]);
  for (const el of all("button.cp-by, button[aria-sort], [aria-sort] button, button[aria-label^='Sort by' i]")) if (!el.closest("th")) faults.push([el, "T2 a sort button outside a column heading"]);
  for (const table of all("table")) {
    if (!table.querySelector("caption")?.textContent?.trim()) faults.push([table, "T2 a table without a caption"]);
    if (!table.querySelector("thead th[scope=col]") || table.querySelector("thead td, thead th:not([scope=col])")) faults.push([table, "T2 a column without its heading"]);
    if ([...table.querySelectorAll("tbody tr")].some((row) => !row.querySelector("th[scope=row], th[scope=rowgroup]"))) faults.push([table, "T2 a row without its name"]);
  }
  return faults.map(([el, fault]) => `${where(el, address)} | ${fault}`);
}

/** The words that reach somebody, also those that are only heard or shown on hover. */
function words(address: string): string[] {
  const found = new Map<string, string[]>(), add = (el: Element, text: string | null) => { const at = where(el, address); found.set(at, [...(found.get(at) ?? []), text ?? ""]); };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walk.nextNode(); node; node = walk.nextNode()) if (!node.parentElement!.closest("script, style")) add(node.parentElement!, node.textContent);
  for (const el of all("[aria-label], [title], [alt], [placeholder]")) for (const name of ["aria-label", "title", "alt", "placeholder"]) add(el, el.getAttribute(name));
  return [...found].flatMap(([at, texts]) => refused(ANYWHERE, texts.join("\n")).map((fault) => `${at} | ${fault}`));
}

async function inspect(path: string, address: string) {
  const faults = [...links(), ...tables(address), ...words(address)];
  for (const [name, selector] of [["main", "main, [role=main]"], ["h1", "h1"]] as const) if (all(selector).length !== 1) faults.push(`${address} | S7 ${all(selector).length ? "more than one" : "no"} ${name}`);
  if (ITEM.test(address) && decodeURIComponent(location.pathname + location.search) !== decodeURIComponent(path)) faults.push(`${address} | A3 the address does not stay`);
  // axe waits by the real clock. It is asked after the page has been read, and judges what needs no layout.
  vi.useRealTimers();
  const { violations } = await axe.run(document, { rules: { "color-contrast": { enabled: false } }, resultTypes: ["violations"] });
  for (const { id, nodes } of violations) for (const node of nodes) faults.push(`${where(document.querySelector(String(node.target[0])), address)} | axe ${id}`);
  return faults;
}

/* every page of the sample */

/** The pages of the panel by the one name each has: in its address, its menu, its heading, and for Nora. */
const NAMED: Record<string, [name: string, api: string | null]> = {
  "/panel": ["Overview", null], "/panel/people": ["People", "management/people"], "/panel/rooms": ["Groups and rooms", "management/rooms"],
  "/panel/connections": ["Connections", "management/connections"], "/panel/behaviour": ["Behaviour", "management/settings"], "/panel/audit-log": ["Audit log", "management/passes"],
  "/panel/usage": ["Usage", "management/usage"], "/panel/health": ["Health", "system/health"], "/panel/instance": ["This Nora", null],
  "/panel/set-up": ["Set up", "management/set-up-steps"], "/status": ["Health", "system/health"],
};
/** Where the Audit log is. It was called Activity. */
const LOG = read("panel/names.ts").includes('"audit-log"') ? "/panel/audit-log" : "/panel/activity";
const PASS = `${LOG}/pass-wake%3A${"1".padStart(64, "0")}`, CHANGE = `${LOG}/change-${"1".padStart(32, "0")}`;

/** Each page with something of the sample's that only the drawn page shows. */
const PAGES: [path: string, shows: string, address?: string][] = [
  ["/sign-in", "Someone in the group"], ["/sign-in/issuer/login", "Begin again"], ["/approve", "command line"], ["/set-up", "Make a passkey"], ["/privacy", "What Nora keeps"], ["/terms", "Last changed"],
  ["/", "Ask Theo"], ["/threads/thread-dinner", "Sunday hikers"], ["/circle", "Football"], ["/graph", "Football"], ["/people/person-theo", "Print night"], ["/rooms/room-hikers", "On Signal"], ["/pictures", "From posts"],
  ["/nora", "Talk with her"], ["/music", "Paper Boats"], ["/documents", "Boiler repair"], ["/documents?tab=files", "peak-trail", "/documents"], ["/documents/doc-boiler", "Print"], ["/artifacts/file-trail", "182 kB"], ["/files/came-0", "96 kB"],
  ["/you", "What Nora believes"], ["/you?view=control", "What Nora believes", "/you"], ["/settings", "Light or dark"], ["/api", "Nora API"], ["/status", "WhatsApp"], ["/nowhere", "There is no page here"],
  ["/panel", "WhatsApp"], ["/panel/people", "Theo"], ["/panel/rooms", "Sunday hikers"], ["/panel/connections", "Telegram"], ["/panel/behaviour", "Effort"], [LOG, "Reflection"], [`${LOG}?outcome=failed`, "Failed", LOG],
  ["/panel/usage", "Tokens"], ["/panel/health", "WhatsApp"], ["/panel/instance", "Theo"], ["/panel/set-up", "Your own chat account"], ["/panel/rooms/new", "Add a room"], ["/panel/rooms/new-group", "Add a group"],
  ["/panel/people/person-theo", "Theo"], ["/panel/rooms/place-friends", "Sunday hikers"], ["/panel/rooms/room-hikers", "Signal"], ["/panel/connections/telegram", "Telegram"], ["/panel/behaviour/llm.reasoning_effort", "Effort"],
  ["/panel/usage/hearer%2F2", "hearer/2"], ["/panel/set-up/own_account", "Your own chat account"], [PASS, "talker-large", `${LOG}/pass-*`], [CHANGE, "Medium", `${LOG}/change-*`],
];
/** What is not there says so as a page of its own. */
const MISSING: typeof PAGES = [
  ["/threads/nowhere", "not there", "/threads/(not there)"], ["/people/nowhere", "not there", "/people/(not there)"], ["/rooms/nowhere", "not there", "/rooms/(not there)"],
  ["/documents/nowhere", "not there", "/documents/(not there)"], ["/files/nowhere", "not there", "/files/(not there)"], ["/panel/people/nowhere", "Who was given what", "/panel/people/(not there)"],
  ["/panel/rooms/nowhere", "no group or room", "/panel/rooms/(not there)"], [`${LOG}/nowhere`, "no such record", `${LOG}/(not there)`],
];
/** And what can't be read. Each of these shows the same as ever, having nothing to read or keeping what it has; every other says that it can't. */
const AS_EVER: Record<string, string> = { "/circle": "Can't check now", "/pictures": "There is no page here", "/documents": "All rooms", "/documents?tab=files": "All rooms", "/settings": "Light or dark", "/api": "another program" };
const UNREAD: typeof PAGES = [...PAGES, ...MISSING].map(([path, shows, address]) => {
  const open = !path.startsWith("/panel") && /^\/(sign-in|approve|set-up|privacy|terms|you|nowhere)\b/.test(path);
  return [path, AS_EVER[path] ?? (open ? shows : "can't be read"), address];
});

/** How many of the walk's tests ran: with fewer than all, an entry that nothing showed says nothing. */
let walked = 0;
const as = (how: string, pages: typeof PAGES) => pages.map(([path, shows, address = path]): [string, string, string, string] => [how, path, shows, address]);
const WALK = [...as("at a desk", PAGES), ...as("on a phone", PAGES), ...as("at a desk", MISSING), ...as("unread", UNREAD)];
test.each(WALK)("%s: %s keeps the conventions", async (how, path, shows, address) => {
  walked++;
  await open(path, shows, { width: how === "on a phone" ? PHONE : DESKTOP, ...(how === "unread" && { answers: "unread" as const }) });
  const faults = await inspect(path, address);
  const named = how === "at a desk" ? NAMED[address === LOG ? "/panel/audit-log" : address] : undefined;
  if (named && path === address) {
    const [name, api] = named;
    if (api) expect(Object.keys(JSON.parse(read("../contract/v1.json")).paths)).toContain(`/v1/${api}`);
    if (all("h1")[0]?.textContent !== name) faults.push(`${address} | A5 the heading is not "${name}"`);
    if (!all(`.rail a[href="${path}"]`).some((a) => (a.querySelector(".l") ?? a).textContent === name)) faults.push(`${address} | A5 the menu does not say "${name}"`);
  }
  judge(faults);
});

/* addresses */

/** The places that are no collection, and the collections: a plural noun, or one that has no plural. A new one is added here on purpose. */
const PLACES = ["/", "/sign-in", "/sign-in/issuer/$step", "/approve", "/set-up", "/privacy", "/terms", "/circle", "/graph", "/pictures", "/nora", "/music", "/you", "/settings", "/api", "/status", "/health", "/panel", "/$"];
const COLLECTIONS = ["threads", "people", "rooms", "documents", "files"];
const PANEL = ["overview", "people", "rooms", "connections", "behaviour", "audit-log", "usage", "prices", "health", "instance", "set-up"];

test("every address is a place or a collection that is allowed", async () => {
  const [{ router }, { PAGES: panel }] = await Promise.all([import("./router"), import("./panel/names")]);
  const allowed = [...PLACES, "/panel/$page", "/panel/$page/$item", ...COLLECTIONS.flatMap((c) => [`/${c}`, `/${c}/$id`])];
  judge([
    ...Object.keys(router.routesByPath).filter((path) => !allowed.includes(path.replace(/(.)\/$/, "$1"))).map((path) => `routes | A1 ${path}`),
    ...panel.filter((page) => !PANEL.includes(page)).map((page) => `routes | A1 /panel/${page}`),
  ]);
});

const MOVED: [old: string, now: string][] = [["/panel/activity", "/panel/audit-log"], ["/artifacts/file-trail", "/files/file-trail"], ["/status", "/health"]];
test.each(MOVED)("the old address %s leads to %s", async (old, now) => {
  // What it shows there is judged by the walk.
  await open(old, "");
  judge(location.pathname === now ? [] : [`routes | A5 ${old} does not lead to ${now}`]);
});

/* words */

type Words = Record<string, string>;
test("the three catalogues keep to one word for each thing, and to none of the code's", async () => {
  const [{ en }, { hant }, { hans }] = await Promise.all([import("./i18n/en"), import("./i18n/zh-Hant"), import("./i18n/zh-Hans")]);
  const said: Record<"en" | "hant" | "hans", Words> = { en: { ...en }, hant: { ...hant }, hans: { ...hans } };
  // The panel's words, in one file for each language or in one for each part with all three.
  const take = (language: string, words: unknown) => { if (language in said && words && typeof words === "object") Object.assign(said[language as "en"], words); };
  for (const file of Object.values(import.meta.glob<Record<string, unknown>>("./panel/words/*.ts", { eager: true }))) {
    for (const [name, value] of Object.entries(file)) {
      take(name, value);
      if (value && typeof value === "object" && "en" in value) for (const [language, words] of Object.entries(value)) take(language, words);
    }
  }
  for (const words of Object.values(said)) expect(Object.keys(words)).toEqual(expect.arrayContaining(["nav.status", "page.health", "con.do.sign"]));
  /** A plain English word that only looks like one of the code's. */
  const PLAIN = ["en you.may.management.claim_account W1 \"claim\""];
  const faults = Object.entries(said).flatMap(([language, words]) => Object.entries(words).flatMap(([key, value]) => refused(OURS, value.replace(/\{\w+\}/g, "")).map((fault) => `${language} ${key} ${fault}`))).filter((fault) => !PLAIN.includes(fault));
  // Where a thing has its own place, what is said there is the one word and no other.
  const ONE: [key: string, en: string, hant: string, hans: string][] = [
    ["nav.status", "Health", "運作狀況", "运行状况"], ["page.health", "Health", "運作狀況", "运行状况"], ["page.instance", "This Nora", "這個 Nora", "这个 Nora"],
    ["con.do.sign", "Connect again", "重新連接", "重新连接"], ["con.do.relink", "Connect again", "重新連接", "重新连接"], ["manage.nora.job.remembering", "Reflection", "反思", "反思"],
  ];
  for (const [key, ...names] of ONE) (["en", "hant", "hans"] as const).forEach((language, i) => { if (key in said[language] && said[language][key] !== names[i]) faults.push(`${language} ${key} W2 is not "${names[i]}"`); });
  judge(faults.map((fault) => `catalogue | ${fault}`));
});

/** The page of one thing that she did, with every tool of hers in it and one that this version has never heard of. */
test.each(["en", "zh-Hant-HK", "zh-Hans"])("in %s every tool of Nora's has a name, and one that has none is called so", async (language) => {
  expect(TOOLS.length).toBeGreaterThan(60);
  vi.resetModules();
  const { pass } = await import("./api/sample/panel"), tools = [...TOOLS, "not_yet_named"];
  const asked = vi.fn((id: string) => { const of = pass(id); return of && { ...of, tools, uses: tools.map((tool) => ({ at: of.began_at, tool })) }; });
  await open(PASS, "talker-large", { language, sample: { pass: asked } });
  expect(asked).toHaveBeenCalled();
  const page = pageText();
  judge([
    ...tools.filter((tool) => new RegExp(String.raw`(?<![\w-])${tool}(?![\w-])`).test(page) && (tool.includes("_") || tool === "skills")).map((tool) => `tools | W1 ${language} ${tool === "not_yet_named" ? "a tool without a name shows its code" : "a tool shows its code name"}`),
    ...(language === "en" && !page.includes("something this version has no name for") ? ["tools | W1 en a tool without a name is not called so"] : []),
  ]);
});

/* the sample */

test("the sample writes its values as Nora does", async () => {
  vi.resetModules();
  const [panel, { resourceList }] = await Promise.all([import("./api/sample/panel"), import("./api/sample/manage")]);
  const shapes = JSON.parse(read("../contract/shapes.json")) as Record<string, { pattern: string }>;
  const fits = (kind: string, values: (string | null)[]) => values.length > 0 && values.every((v) => new RegExp(shapes[kind]!.pattern).test(v ?? ""));
  const whole = <T>(page: (cursor: string | null) => { items: T[]; next_cursor: string | null }) => { const items: T[] = []; let cursor: string | null = null; do { const next = page(cursor); items.push(...next.items); cursor = next.next_cursor; } while (cursor); return items; };
  const passes = whole((cursor) => panel.passes({}, cursor)), changes = whole((cursor) => panel.changed(cursor)), prices = panel.prices().items, tools = passes.flatMap((p) => [...p.tools, ...panel.pass(p.id)!.uses.map((u) => u.tool)]);
  const held: [boolean, string][] = [
    [fits("pass", passes.map((p) => p.id)), "pass ids"], [fits("trace", passes.map((p) => p.trace_id)), "trace ids"], [fits("change", changes.map((c) => c.id)), "change ids"],
    [fits("tool", tools) && tools.every((tool) => TOOLS.includes(tool)) && tools.includes("graph_read"), "tool names"],
    [fits("usage", panel.usage(14, "model").items.map((u) => u.id)), "usage ids"], [fits("counts", [panel.counts(14).id]), "count ids"],
    [prices.some((p) => /^[^/]+\/[^/]+$/.test(p.id)), "a model with a stroke in its name"],
    [changes.some((c) => /^\p{L}{40}$/u.test(c.by?.name ?? "")), "a name of 40 letters"],
    [fits("resource", resourceList().payload!.items.map((r) => r.id)), "room and group ids"],
  ];
  judge(held.filter(([is]) => !is).map(([, what]) => `sample | W3 ${what}`));
});

/* the list itself */

test("every entry of the red list still applies, and stands there once", ({ skip }) => {
  const entries = Object.values(RED).flat();
  expect(entries.filter((entry, i) => entries.indexOf(entry) !== i)).toEqual([]);
  // Asked for alone or with a filter, most of the pages were not looked at.
  if (walked < WALK.length) skip();
  expect(entries.filter((entry) => !seen.has(entry)), "repaired: take it out of conventions.red.ts").toEqual([]);
});
