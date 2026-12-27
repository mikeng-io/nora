import { QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import type { Place } from "../api/managed";
import type { PageName } from "./names";

vi.mock("@tanstack/react-router", () => ({ Link: ({ children, to, activeOptions: _, viewTransition: __, ...rest }: { children: ReactNode; to: string; activeOptions?: unknown; viewTransition?: unknown }) => <a href={to} {...rest}>{children}</a>, Navigate: ({ to }: { to: string }) => <i data-sent={to} /> }));
vi.mock("@portal/ui/dialog", () => import("../shell/inPlace"));

let root: Root | undefined, box: HTMLElement;
type Asks = { until?: string; places?: (all: Place[]) => Place[]; real?: (url: URL) => Response | null; oneGroup?: boolean };
/** One page of the panel beside its menu, over a fresh sample or, with `real`, over a Nora who answers as the sample but where that says otherwise. */
async function open(page: PageName, { until = "h1, [data-sent]", places, real, oneGroup = false }: Asks = {}) {
  vi.restoreAllMocks();
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("fetch", async (request: Request) => real(new URL(request.url)) ?? (await import("../api/sample/fetch")).sampleFetch(request));
  }
  const [{ default: PanelPage }, { default: Menu }, { addressOf }, { ProofAsked }, { session }, { demo }, { standing }, { onAnnounce }, { newCache }] = await Promise.all([
    import("./PanelPage"), import("./Menu"), import("./pages"), import("../shell/proof"), import("../shell/session"), import("../api/demo"), import("../api/sample/manage"), import("../api/sample/state"), import("../api/cache"),
  ]);
  demo.oneGroup.set(oneGroup);
  if (places) { const all = standing.places; vi.spyOn(standing, "places").mockImplementation(() => places(all())); }
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = newCache();
  onAnnounce(() => void client.invalidateQueries());
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><div className="rail"><Menu path={addressOf(page)} phone={false} /></div><main><PanelPage page={page} /></main><ProofAsked /></QueryClientProvider>));
  await sees(() => { expect(box.querySelector(`main :is(${until})`)).not.toBeNull(); expect(client.isFetching()).toBe(0); });
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  return { client };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const menu = () => [...box.querySelectorAll(".cp-menu a")].map((a) => a.textContent);
const main = () => box.querySelector("main")!;
/** What can be pressed or filled in on a page, but for the ways to other pages. */
const controls = () => [...main().querySelectorAll("button, input:not([aria-hidden=true]), select, [role=switch], [role=combobox]")];

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } unobserve() {} disconnect() {} });
  // The sample takes its time as Nora would; here it takes a fifth of it.
  const real = setTimeout;
  vi.stubGlobal("setTimeout", (does: () => void, ms = 0) => real(does, ms / 5));
  localStorage.clear();
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const EVERY = ["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Activity", "Usage", "Health", "This instance", "Set up"];
test("whoever holds everything finds every page, and the menu says which one is open", async () => {
  await open("usage");
  expect(menu()).toEqual(EVERY);
  expect([...box.querySelectorAll(".cp-menu [aria-current]")].map((a) => a.textContent)).toEqual(["Usage"]);
  expect(box.querySelector(".rail .cp-back")!.getAttribute("href")).toBe("/");
});

test("whoever looks after one group finds People, Groups and rooms and Health, and no sign of the rest", async () => {
  await open("people", { oneGroup: true });
  expect(menu()).toEqual(["People", "Groups and rooms", "Health"]);
  await act(async () => root!.unmount());
  box.remove();
  // Its first page is where the way into the panel leads, and the address of another is one that does not exist.
  await open("overview", { oneGroup: true });
  expect(main().querySelector("[data-sent]")!.getAttribute("data-sent")).toBe("/panel/people");
  for (const page of ["connections", "behaviour", "activity", "usage", "instance", "set-up"] as const) {
    await act(async () => root!.unmount());
    box.remove();
    await open(page, { oneGroup: true });
    expect([page, main().querySelector("h1")!.textContent]).toEqual([page, "There is no page here"]);
  }
});

test("each of the two actions on the instance opens its own pages", async () => {
  const only = (action: string) => ({ places: (all: Place[]) => all.filter((p) => p.kind === "workspace").map((p) => ({ ...p, actions: [action] as never })), real: (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "nothing_found", when: "2026-12-28T08:00:00Z", payload: null })) : null) });
  await open("overview", only("manage_credentials"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Health", "This instance"]);
  await act(async () => root!.unmount());
  box.remove();
  await open("overview", only("manage_settings"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Behaviour", "Activity", "Usage", "Health", "This instance"]);
});

test("whoever looks after nothing is told so and led to their own page", async () => {
  await open("overview", { places: () => [] });
  expect([menu(), main().textContent, main().querySelector("a")!.getAttribute("href")]).toEqual([[], "NoraControl panelYou look after nothing here.Go to your own page", "/you"]);
});

test("the overview begins with what needs somebody", async () => {
  await open("overview", { until: ".cp-lately li" });
  expect([...main().querySelectorAll(".cp-needs b")].map((b) => b.textContent)).toEqual(["WhatsApp needs you.", "Still to set up: Your own chat account."]);
  expect([...main().querySelectorAll(".cp-needs a")].map((a) => a.getAttribute("href"))).toEqual(["/panel/connections", "/panel/set-up"]);
});

const gone = async () => { await act(async () => root!.unmount()); box.remove(); };
const FAULT = JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null });
const noSetup = (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(FAULT, { status: 503 }) : null);
/** The instance as the contract has it today: a workspace without the two actions of the panel, and with the name it has there. */
const today = (all: Place[]) => all.map((p) => (p.kind === "workspace" ? { ...p, name: "default", actions: ["manage_grants"] as never } : p));

test.each(["overview", "connections", "behaviour", "instance", "activity", "usage", "set-up"] as const)("once the right is gone %s is gone with it, and so is all that was read by it", async (page) => {
  let all = true;
  const { client } = await open(page, { places: (every) => (all ? every : every.filter((p) => p.id === "place-books" || p.parent === "place-books")) });
  const kept = () => client.getQueryCache().getAll().filter((x) => x.state.data !== undefined).map((x) => x.queryKey.slice(0, 3).join(" ")).filter((key) => key === "managed setup" || key.startsWith("managed panel"));
  expect(kept()).toContain("managed setup");
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(menu()).toEqual(["People", "Groups and rooms", "Health"]));
  await sees(() => expect(kept()).toEqual([]));
  expect(main().querySelector(".cp-way, .cp-sets, .cp-needs, .cp-sheet, .cp-row, .cp-steps, [role=switch], dl.told")).toBeNull();
});

test("a Nora without the two actions who can't say how she is set up has Connections and Behaviour all the same, and each says what can't be read", async () => {
  for (const page of ["overview", "connections", "behaviour"] as const) {
    if (root && box.isConnected) await gone();
    await open(page, { places: today, real: noSetup });
    expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Health", "This instance"]);
    expect([page, main().querySelector(".note.bad")?.textContent]).toEqual([page, expect.stringMatching(/can't be read right now/)]);
    expect(main().textContent).not.toContain("Nothing needs you");
    expect([page, main().textContent!.includes("Her accounts and keys can't be shown here yet")]).toEqual([page, false]);
  }
});

/** The connections and steps of the sample, made into others. */
async function standing(states: Record<string, string>, steps: "done" | "unread" = "done") {
  const sample = await import("../api/sample/panel"), { connections } = sample, all = connections();
  vi.doMock("../api/sample/panel", () => ({ ...sample, connections: () => ({ ...all, items: all.items.map((c) => ({ ...c, state: states[c.id] ?? "connected" })) }), steps: () => { if (steps === "unread") throw new Error("no line"); return { items: [{ id: "model", state: "done" }], complete: true }; } }));
}
afterEach(() => void vi.doUnmock("../api/sample/panel"));

test("that nothing needs somebody is said only when every connection stands as it should and the steps were read", async () => {
  const says = () => [main().querySelector(".cp-well")?.textContent, ...[...main().querySelectorAll(".cp-needs b")].map((b) => b.textContent)];
  await standing({ search: "not_set_up", signal: "paused" });
  await open("overview");
  expect(says()).toEqual(["Nothing needs you."]);
  await gone();
  await standing({ maps: "not_working", signal: "partly", discord: "unknown" });
  await open("overview");
  expect(says()).toEqual([undefined, "Only part of Signal is connected.", "How Discord stands isn't known.", "Maps is not working."]);
});

test("where the steps can't be read, that nothing needs somebody is not said", async () => {
  await standing({}, "unread");
  await open("overview");
  expect([main().querySelector(".cp-well")?.textContent, main().textContent!.includes("The steps of the first set-up")]).toEqual(["Every connection is as it should be.", true]);
  await gone();
  await open("set-up");
  expect(main().querySelector("h1")!.textContent).toBe("Set up");
});

test("the page of the steps waits for them, and never says meanwhile that it is not there", async () => {
  const seen: string[] = [], watch = new MutationObserver(() => { const h1 = document.querySelector("main h1"); if (h1) seen.push(h1.textContent!); });
  watch.observe(document.body, { childList: true, subtree: true });
  await open("set-up");
  watch.disconnect();
  expect([...new Set(seen)]).toEqual(["Set up"]);
});

test("the group that was chosen among the people is the one whose rooms are shown, until somebody else is here", async () => {
  await open("people");
  await press(button(main(), "Book circle"));
  await sees(() => expect(button(main(), "Book circle")!.getAttribute("aria-pressed")).toBe("true"));
  const { chosen } = await import("../manage/chosen"), { askAgain } = await import("../shell/session");
  await gone();
  await open("rooms");
  expect([button(main(), "Book circle")!.getAttribute("aria-pressed"), button(main(), "Friends")!.getAttribute("aria-pressed")]).toEqual(["true", "false"]);
  await gone();
  askAgain();
  expect(chosen.get()).toBeNull();
});

test("the instance is called Nora while the contract has no name for it, and the page says so where the menu can't", async () => {
  await open("overview", { places: today });
  expect([box.querySelector(".cp-mark b")!.textContent, main().querySelector(".cp-of")!.textContent, box.textContent!.includes("default")]).toEqual(["Nora", "Nora", false]);
});

test("a chat that no longer lets her in says what to do, and so does a key that is refused", async () => {
  await standing({ telegram: "needs_you", maps: "needs_you" });
  await open("connections");
  expect([...main().querySelectorAll(".cp-do")].map((d) => d.textContent)).toEqual([
    "The service no longer lets her in. Sign her in again, or give her a new key, on Nora's own machine.", "The service no longer takes her key. Give her a new one on Nora's own machine.",
  ]);
});

test("every value of a row carries its name for whoever hears it", async () => {
  await open("connections");
  const signal = main().querySelector(".cp-way")!;
  expect([...signal.querySelectorAll(".cp-name")].map((n) => n.textContent!.trim())).toEqual(["Account", "Key", "Since", "Last message"]);
  await gone();
  await open("rooms", { until: ".room" });
  expect(main().querySelector(".room .head")!.textContent).toMatch(/Takes in: .+Where people are: .+Writes by herself: /);
  expect(main().querySelector(".room .column[aria-hidden]")).toBeNull();
});

test("an empty page of a list that goes on is passed over", async () => {
  const sample = await import("../api/sample/panel"), { passes } = sample;
  vi.doMock("../api/sample/panel", () => ({ ...sample, passes: (narrowed: object, cursor: string | null) => (cursor === null ? { items: [], complete: true, next_cursor: "on" } : passes(narrowed, cursor === "on" ? null : cursor)) }));
  await open("activity", { until: ".cp-row" });
  expect(main().querySelectorAll(".cp-one").length).toBeGreaterThan(5);
});

test("a change of who looks after something names it", async () => {
  await open("activity");
  await choose("Kind", "Changes");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toContain("May now look after Book circle: Theo"));
});

test("where Nora has no route for a part yet the page says so in one quiet line, and shows the rest", async () => {
  const real = () => null;
  await open("behaviour", { real });
  expect(main().textContent).toContain("Her settings can't be shown here yet.");
  expect(main().textContent).toContain("Talkingtalker-large");
  expect(main().querySelector("[role=switch]")).not.toBeNull();
  for (const [page, says] of [["activity", ["What she did", "The things she did beside that", "What was changed"]], ["usage", ["What it took"]], ["connections", ["Her accounts and keys"]]] as const) {
    await act(async () => root!.unmount());
    box.remove();
    await open(page, { real });
    expect([page, [...main().querySelectorAll(".unserved")].map((u) => u.textContent)]).toEqual([page, says.map((what) => `${what} can't be shown here yet.`)]);
    expect(main().querySelector(".note.bad")).toBeNull();
  }
  // Those that how she is set up names are there all the same, and so is linking again.
  expect(main().querySelectorAll(".cp-way")).toHaveLength(6);
  expect(button(main(), "Link again")).toBeDefined();
});

test("a fault in how she is set up hides no page, and is said", async () => {
  await open("instance", { oneGroup: false, places: (all) => all.filter((p) => p.kind !== "workspace"), real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect(menu()).toContain("This instance");
  expect(main().textContent).toContain("How Nora is set up can't be read right now.");
  await act(async () => root!.unmount());
  box.remove();
  // Of a page that is switched it is then said that it can't be told, and never that it is off.
  await open("behaviour", { real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect([main().textContent!.includes("Whether Pictures is on can't be told right now."), main().querySelector("[role=switch]")]).toEqual([true, null]);
});

test("a setting says what it does, its value and where that comes from, and what runs until the next start", async () => {
  await open("behaviour");
  const row = (name: string) => [...main().querySelectorAll(".cp-sets li")].find((li) => li.querySelector("b")!.textContent === name)!.textContent;
  expect(row("Effort when talking")).toMatch(/^Effort when talkingHow long she thinks.*LowSet .* by Ines$/);
  expect(row("Reflection")).toMatch(/thinker-smallDefault$/);
  expect(row("Conversations at once")).toMatch(/Runs now: 2\. From the next start: 4\.$/);
  // What can't be changed yet is no control.
  expect(controls().map((c) => c.getAttribute("aria-labelledby"))).toEqual(["feature-gallery"]);
});

test("of a key it is told since when and by whom, and there is no field with anything in it", async () => {
  await open("connections");
  const way = (name: string) => [...main().querySelectorAll(".cp-way")].find((li) => li.querySelector("b")!.textContent === name)!;
  expect(way("Maps").textContent).toMatch(/Given .*, by Theo/);
  expect(way("Web search").textContent).toBe("Web searchNot set up");
  expect(controls().map((c) => c.textContent)).toEqual(["Link again"]);
});

/** One card by its name. */
const box_ = (name: string) => [...main().querySelectorAll("[role=region]")].find((c) => c.querySelector("h2")?.textContent === name)!;
const rows = () => [...main().querySelectorAll(".cp-row")];
/** Chooses something from one of the lists over the page. */
async function choose(list: string, name: string) {
  await press(main().querySelector(`[role=combobox][aria-label="${list}"]`));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].some((o) => o.textContent === name)).toBe(true));
  await press([...document.querySelectorAll("[role=option]")].find((o) => o.textContent === name));
}

test("what she did and what was changed are one list, newest first, and nothing is missing where one of the two goes on", async () => {
  await open("activity");
  const times = () => rows().map((r) => Date.parse(r.querySelector("time")!.dateTime));
  const { passes, acts, changed } = await import("../api/sample/panel"), first = passes({}, null).items.map((r) => Date.parse(r.began_at)), whole = [...first, ...[...acts({}, null).items, ...changed({}, null).items].map((r) => Date.parse(r.at))];
  expect(times()).toEqual([...times()].sort((a, b) => b - a));
  // A change that is older than the last thing she did that was read waits until the rest was read too.
  const last = Math.min(...first);
  expect(times().length).toBe(whole.filter((at) => at >= last - 1_000).length);
  expect(times().length).toBeLessThan(whole.length);
  await press(button(main(), "Show earlier"));
  await sees(() => expect(times().length).toBeGreaterThan(whole.length));
  expect(times()).toEqual([...times()].sort((a, b) => b - a));
});

test("the list is narrowed by kind, outcome and who changed something, whom only changes name", async () => {
  await open("activity");
  await choose("How it ended", "Failed");
  await sees(() => expect(new Set(rows().map((r) => r.querySelector(".st")!.textContent))).toEqual(new Set(["Failed"])));
  await choose("How it ended", "However it ended");
  await choose("Changed by", "Theo");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Switched a page: PicturesOff to On", "Replaced a key: Maps", "Replaced a key: Maps"]));
  expect(main().querySelector("[role=combobox][aria-label=Kind]")!.textContent).toContain("Changes");
}, 15_000);

test("a pass opened tells what woke her, models, tokens and tools", async () => {
  await open("activity");
  await press(rows()[0]);
  await sees(() => expect(main().querySelector(".cp-one .told")).not.toBeNull());
  expect([...main().querySelectorAll(".cp-one .told > div")].map((d) => d.textContent)).toEqual([
    "Woken byA message to her", "Took6.2 sec", "Modelstalker-large 2 calls, 14.1K in, 220 out", "ToolsPlaces", "What she sentSent", "Trace5f0c9a3e7d21",
  ]);
});

test("what was not told is no zero, and a sum with a model that has no price says that it is not whole", async () => {
  await open("usage", { until: ".cp-sheet" });
  const cells = (name: string) => [...[...main().querySelectorAll(".cp-sheet tbody tr")].find((r) => r.querySelector("th")!.textContent === name)!.querySelectorAll("td")].slice(1).map((c) => c.textContent);
  expect(cells("Hearing voice messages")).toEqual(["Not known", "Not known", "Not known", "Not known"]);
  expect(cells("Looking at pictures").at(-1)).toBe("Not priced");
  expect(box_("Cost at list price").textContent).toContain("Not whole: some calls have no price.");
  expect(box_("Private rooms").textContent).toContain("once the month is over");
  // Private rooms are one sum a month, in no group.
  await press(button(main(), "Group"));
  await sees(() => expect([...main().querySelectorAll(".cp-sheet tbody")][0]!.querySelectorAll("tr")).toHaveLength(2));
  expect([...main().querySelectorAll(".cp-sheet tbody")][0]!.textContent).not.toContain("rivate");
});

const figure = (name: string) => [box_(name).querySelector(".cp-figure")!.textContent, box_(name).querySelector(".cp-change")!.textContent];
/** The sample with something else for some of its reads. */
async function answering(what: (sample: typeof import("../api/sample/panel")) => object) { const sample = await import("../api/sample/panel"); vi.doMock("../api/sample/panel", () => ({ ...sample, ...what(sample) })); return sample; }

test("the figures are held against as many whole days before, and each leads to its page", async () => {
  const { counts } = await import("../api/sample/panel"), { days } = counts(14), sum = (some: typeof days) => some.reduce((n, d) => n + d.answered, 0), by = Math.round((sum(days.slice(14, -1)) / sum(days.slice(1, 14)) - 1) * 100);
  await open("overview");
  expect(figure("Messages answered")).toEqual([String(sum(days.slice(-14))), expect.stringContaining(`${by}% more`)]);
  expect(figure("Time to answer")).toEqual(["6.3 sec", expect.stringContaining("11% shorter")]);
  expect(["Messages answered", "Time to answer", "Tokens", "Cost at list price"].map((n) => box_(n).querySelector("h2 a")!.getAttribute("href"))).toEqual(["/panel/activity", "/panel/activity", "/panel/usage", "/panel/usage"]);
  await press(button(main(), "30 days"));
  await sees(() => expect(figure("Messages answered")[1]).toContain("29 days before"));
});

test("nothing is said to be more or less than days that were not recorded", async () => {
  await answering(({ counts, usage }) => ({
    counts: (n: 14 | 30) => ({ ...counts(n), days: counts(n).days.slice(-n - 3), middle_seconds_before: null }),
    usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), { days } = counts(14); return of[1] === "day" ? { ...page, items: page.items.filter((i) => i.value !== null && i.value >= days[8]!.day) } : page; },
  }));
  await open("overview");
  for (const name of ["Messages answered", "Time to answer", "Tokens", "Cost at list price"]) expect([name, figure(name)[1]]).toEqual([name, "Nothing to compare with yet"]);
});

test("every chart can be read as a table, and no drawing is read out", async () => {
  const { counts } = await import("../api/sample/panel"), { days, hours, units } = counts(14);
  // The library draws only where there is room, and there is none here by itself.
  const measured = vi.fn(() => new DOMRect(0, 0, 600, 280)), own = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = measured;
  onTestFinished(() => { Element.prototype.getBoundingClientRect = own; });
  await open("overview");
  const table = (name: string) => [...main().querySelectorAll(`table[aria-label="${name}"] tbody tr`)].map((r) => [...r.querySelectorAll("td")].map((c) => Number(c.textContent)));
  const each = (c: (typeof days)[number] | (typeof units)[number]) => [c.answered, c.reflected, c.own, c.silent, c.failed];
  expect(table("What she did")).toEqual(days.slice(-14).map(each));
  expect(table("Groups")).toEqual(units.map(each));
  expect(table("When she is busy").map(([n]) => n)).toEqual(hours.map((h) => h.answered + h.reflected + h.own + h.silent + h.failed));
  await sees(() => expect(main().querySelectorAll("svg.recharts-surface").length).toBeGreaterThan(5));
  for (const svg of main().querySelectorAll("svg.recharts-surface")) expect(svg.closest("[aria-hidden=true]")).not.toBeNull();
  expect(main().querySelector(".cp-chart [tabindex='0']")).toBeNull();
});

test("a part that can't be read says so for itself, and the others stand", async () => {
  await answering(() => ({ counts: () => { throw new TypeError("no line"); } }));
  await open("overview");
  expect(box_("Messages answered").querySelector("[role=status]")!.textContent).toContain("How much she did");
  expect([box_("Tokens").querySelector(".cp-figure"), box_("Connections").querySelector(".cp-list"), box_("Last changes").querySelector("li")].every(Boolean)).toBe(true);
});

test("a part that no route tells yet says so for itself", async () => {
  await open("overview", { real: () => null });
  expect(box_("What she did").textContent).toContain("How much she did can't be shown here yet.");
  expect(box_("Tokens").textContent).toContain("What it took can't be shown here yet.");
  expect(box_("Connections").querySelectorAll(".cp-list li").length).toBeGreaterThan(2);
});

test("a cost is said to be at list price only while every price in it is", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i, n) => (n ? i : { ...i, list_price: false })) }; } }));
  await open("usage", { until: ".cp-sheet" });
  expect([!!box_("Cost"), !!box_("Cost at list price")]).toEqual([true, false]);
});

test("a flat plan costs nothing, which is another thing than having no price", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_price: 0, costs: [{ currency: "USD", amount: "0" }] })) }; } }));
  await open("usage", { until: ".cp-sheet" });
  expect(box_("Cost at list price").querySelector(".cp-figure")!.textContent).toBe("US$0.00");
});

test("a word that a page of the panel says is said in each language, and in its own script", async () => {
  const [{ en }, { hant }, { hans }] = await Promise.all([import("./words/en"), import("./words/zh-Hant"), import("./words/zh-Hans")]);
  const blanks = (text: string) => [...new Set(text.match(/\{\w+\}/g))].sort();
  for (const words of [hant, hans]) for (const [key, text] of Object.entries(words)) expect([key, blanks(text), text.trim() !== ""]).toEqual([key, blanks(en[key as keyof typeof en]), true]);
  const decoded = (encoding: string, first: number, last: number) => { const d = new TextDecoder(encoding), all = new Set<string>(); for (let a = first; a <= last; a++) for (let b = encoding === "big5" ? 0x40 : 0xa1; b <= 0xfe; b++) all.add(d.decode(new Uint8Array([a, b]))); return all; };
  const { settings } = await import("../api/sample/panel"), declared = (l: "zh-Hant-HK" | "zh-Hans") => JSON.stringify(settings().items.map((s) => s.words[l]));
  const strange = (text: string, known: Set<string>) => [...new Set(text.match(/\p{Script=Han}/gu))].filter((c) => !known.has(c));
  expect(strange(Object.values(hant).join("") + declared("zh-Hant-HK"), decoded("big5", 0xa4, 0xf9)).filter((c) => !"着".includes(c))).toEqual([]);
  expect(strange(Object.values(hans).join("") + declared("zh-Hans"), decoded("gbk", 0xb0, 0xf7))).toEqual([]);
});

const lever = () => box.querySelector<HTMLElement>("[aria-labelledby=feature-gallery]");
const gallery = () => [lever()?.getAttribute("aria-checked"), lever()?.closest(".kept")!.querySelector("span:last-child")!.textContent];

test("the pictures are switched for everybody once somebody proved who they are, and it is said by whom", async () => {
  await open("behaviour");
  const { sampleState } = await import("../api/sample/state");
  sampleState.signedInAgain = false;
  expect(gallery()).toEqual(["true", expect.stringMatching(/^On since .*, by Theo$/)]);
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect([sampleState.gallery.on, lever()!.getAttribute("aria-checked")]).toEqual([true, "true"]);
  await press(button(box, "Leave it as it is"));
  sampleState.signedInAgain = true;
  await sees(() => expect(lever()!.hasAttribute("disabled")).toBe(false));
  await press(lever());
  await sees(() => expect(gallery()).toEqual(["false", expect.stringMatching(/^Off since .*, by Ines$/)]));
  expect(sampleState.gallery.on).toBe(false);
});

test("a switch that Nora refuses stays as it stands, and that is said", async () => {
  await open("behaviour");
  const { routes } = await import("../api/sample/fetch");
  const door = routes.find(([method, path]) => method === "POST" && path.test("/v1/management/operations"))!;
  door[2] = () => new Response(JSON.stringify({ outcome: "denied", when: "2026-10-25T08:00:00Z", payload: null }), { headers: { "Content-Type": "application/json" } });
  await press(lever());
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBeTruthy());
  expect(lever()!.getAttribute("aria-checked")).toBe("true");
});

/** Presses *Link again* as somebody who proved who they are, and has the page look for the `looks`th time. */
async function linking(ends = "linked", looks = 1) {
  await open("connections", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends } });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector(".again [role=status]")?.textContent).toBe("Asking WhatsApp for a code."));
  sampleState.relink!.looks = looks;
  return sampleState;
}
const linkSays = () => box.querySelector(".again [role=status]")?.textContent;

test("WhatsApp is linked again with a code that is drawn on the page, and the button goes once it is", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")?.getAttribute("aria-label")).toBe("Code to scan with WhatsApp"));
  expect([box.querySelector(".again .qr")!.getAttribute("viewBox"), linkSays()]).toEqual(["0 0 65 65", expect.stringContaining("tap Link a device and scan this")]);
  state.relink!.looks = 12;
  await sees(() => expect(box.querySelector(".cp-way:nth-child(3) .st")!.textContent).toBe("Connected"));
  expect(box.querySelector(".again")).toBeNull();
}, 10_000);

test("a phone with another number is told apart, and another try is a new request", async () => {
  const state = await linking("other_number", 12);
  await sees(() => expect(linkSays()).toContain("another number than the one Nora had"));
  const first = state.relink!.id;
  expect(box.querySelector(".again .qr")).toBeNull();
  await press(button(box, "Try again"));
  await sees(() => expect(linkSays()).toBe("Asking WhatsApp for a code."));
  expect(state.relink!.id).not.toBe(first);
}, 10_000);

test("a code is not shown any more once it was stopped or Nora does not answer", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")).not.toBeNull());
  const { api } = await import("../api/client");
  const gone = vi.spyOn(api, "GET").mockRejectedValue(new TypeError("no line"));
  await sees(() => expect(linkSays()).toBe("Nora can't be reached just now. Trying again."));
  expect(box.querySelector(".again .qr")).toBeNull();
  gone.mockRestore();
  await press(button(box, "Stop"));
  const { looks } = state.relink!;
  await act(async () => { await new Promise((told) => setTimeout(told, 2_200)); });
  expect([linkSays(), state.relink!.looks, !!button(box, "Link again")]).toEqual([undefined, looks, true]);
}, 12_000);

test("linking WhatsApp again asks who it is first, and nothing is asked of WhatsApp when that is left", async () => {
  await open("connections", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: false, relink: null });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(sampleState.relink).toBeNull();
});
