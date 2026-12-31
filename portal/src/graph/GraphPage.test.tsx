import { QueryClientProvider } from "@tanstack/react-query";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import type { ThreadItem } from "../api/client";
import type { Holding } from "../api/holdings";
import { sampleAttached } from "../api/sample/photos";
import { talk } from "../conversation/state";
import { session } from "../shell/session";
import { setMoving } from "../thread/pace";
import { zone } from "../zone";
import GraphPage, { type GraphSearch } from "./GraphPage";
import { ben, given, hours, line, matter, memory, nora, NOW, row, surface } from "./testing";

let go: (to: GraphSearch) => void;
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => ({ search }: { search: GraphSearch }) => go(search), Link: ({ children, to, params }: { children: ReactNode; to: string; params: { id: string } }) => <a href={to.replace("$id", params.id)}>{children}</a> }));
vi.mock("../now", () => ({ nowMs: () => Date.now(), now: () => new Date(), useNow: () => Date.now(), pace: () => 1 }));
/** What Threads lists, or by default that it cannot be read, and then the picture finds what goes on by itself. */
let listed: { items: ThreadItem[]; error: unknown; all: boolean; partly: boolean };
vi.mock("../threads/data", async (original) => ({ ...(await original<object>()), useThreads: () => listed }));
vi.mock("../api/holdings", async (original) => ({ ...(await original<object>()), ...(await import("./testing")).answers }));

let root: Root | undefined, box: HTMLElement, client: ReturnType<typeof memory>;
async function open(rows: Holding[], search: GraphSearch = {}, how: Partial<typeof nora> = {}) {
  client = memory();
  nora.begin(rows);
  Object.assign(nora, how);
  function Page() {
    const [at, setAt] = useState(search);
    go = setAt;
    return <GraphPage search={at} came="/" />;
  }
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><Page /></QueryClientProvider>));
  await pass(4_000);
  // What was drawn in that time may ask for words of its own.
  for (let i = 0; i < 3; i++) await pass(50);
}
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const press = async (key: string) => { await act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }))); await pass(3_000); };
const click = async (el: Element) => { await act(async () => { (el as HTMLElement).focus(); (el as HTMLElement).click(); }); await pass(600); };
const find = <T extends Element = HTMLElement>(what: string) => box.querySelector<T>(what)!;

beforeEach(() => {
  listed = { items: [], error: new Error("not read"), all: false, partly: false };
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers({ now: NOW, toFake: ["Date", "setTimeout", "clearTimeout", "setInterval", "clearInterval", "requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  vi.stubGlobal("ResizeObserver", class { constructor(private readonly call: (all: { target: Element }[]) => void) {} observe(target: Element) { this.call([{ target }]); } disconnect() {} unobserve() {} });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(surface);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("convo") ? new DOMRect(1050, 0, 390, 900) : new DOMRect(0, 0, 1440, 900);
  });
  vi.stubGlobal("getComputedStyle", (el: HTMLElement) => ({ color: "rgb(1, 2, 3)", position: el.style.position, visibility: el.style.visibility }));
  session.set({ ...session.get(), sure: true, me: { person: ben } });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root?.unmount(); setMoving(true); talk.open.set(true); });
  root = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

test.each([["no time at all", -0.0001], ["a day", 0.9], ["an hour", 1 / 24], ["three days", 2.9], ["a week", 7]])("whoever has been here for %s can watch it being woven, and it comes to an end", async (_, days) => {
  await open([row("hello", "item", "message", days * 24, { by: "ben" }), row("hi", "item", "message", Math.min(0.5, days * 24), { by: "ann" })]);
  const weave = find(".gtime button"), was = weave.getAttribute("aria-label");
  await click(weave);
  expect(weave.getAttribute("aria-label")).not.toBe(was);
  expect(Number(find<HTMLInputElement>(".gtime input").value)).toBeLessThan(0);
  await pass(16_000);
  expect(weave.getAttribute("aria-label")).toBe(was);
  expect(find<HTMLInputElement>(".gtime input").value).toBe("0");
  const bars = [...box.querySelectorAll(".gtime rect")].flatMap((r) => [...r.attributes].map((a) => Number(a.value)));
  expect([bars.length > 0, bars.every(Number.isFinite)]).toEqual([true, true]);
});

test("a matter is told to its end though nothing says when its next step is due, and the keyboard stays with it", async () => {
  await open(matter().map((r) => ({ ...r, due_at: null })), { tell: "aim" });
  const says = find(".gsay");
  expect(says.textContent).toContain("words of asked");
  for (const word of ["agreed", "belief", "aim", "step"]) {
    await press("ArrowRight");
    expect(says.textContent).toContain(`words of ${word}`);
  }
  await click(find(".greel > button:nth-last-of-type(2)"));
  expect(find(".gacts")).toBeTruthy();
  expect(find(".gsay")).toBe(says);
  expect(find(".gtell").contains(document.activeElement)).toBe(true);
  // There is nothing else to tell, so nothing else is offered.
  expect([...box.querySelectorAll(".gacts button")].map((b) => b.textContent)).toEqual(["Tell it again", "Look around"]);
  await click(find(".gacts button"));
  expect(says.textContent).toContain("words of asked");
  expect(find(".gtell").contains(document.activeElement)).toBe(true);
  await press("Escape");
  expect(find(".gtell")).toBeNull();
});

test("what is new can be played only while there is something new", async () => {
  const offered = () => [...box.querySelectorAll(".gtop button")].some((b) => b.textContent === "What did I miss?");
  await open(matter());
  expect(offered()).toBe(true);
  await act(async () => root!.unmount());
  await open(matter().map((r) => ({ ...r, at: hours(-24 * 8), written_at: hours(-24 * 8) })));
  expect(offered()).toBe(false);
});

test("a belief is worded as it stands: held, held at the time, or questioned and then never as sure", async () => {
  const told = async (more: Partial<Holding>, id = "belief", where = ".gself") => {
    await open([...matter().map((r) => (r.id === "belief" ? { ...r, ...more } : r)), row("leans", "claim", "trait", 2, { state: "current", lines: line("draws_on", "belief") })], { row: id });
    const words = find(where).textContent!;
    await act(async () => root!.unmount());
    return words;
  };
  expect(await told({})).toMatch(/Nora believes.*She is sure of it/);
  expect(await told({ state: "settled", ended_at: hours(-1) })).toMatch(/Nora believed.*She was sure of it/);
  const questioned = await told({ state: "disputed" });
  expect(questioned).toContain("questioned");
  expect(questioned).not.toMatch(/sure of it/);
  expect(await told({ state: "disputed" }, "leans", ".gside")).toContain("questioned");
});

test("the keyboard walks only what is there at the moment shown", async () => {
  await open(matter());
  const range = find<HTMLInputElement>(".gtime input");
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(range, "-0.25"); range.dispatchEvent(new Event("input", { bubbles: true })); });
  await pass(100);
  find(".gstage").focus();
  const heard = () => find("p.sr").textContent;
  await press("ArrowRight");
  expect(heard()).toContain("words of belief");
  for (const key of ["ArrowUp", "ArrowRight", "ArrowRight"]) await press(key);
  expect(heard()).toContain("words of belief");
  await press("ArrowDown");
  expect(heard()).toContain("A conversation");
});

test("when Nora names another zone what is due and a row that is read tell their times anew, and the picture stays", async () => {
  const home = zone.get();
  onTestFinished(() => zone.set(home));
  zone.set("UTC");
  await open(matter());
  const flag = find(".gflag:has(.will-t)"), due = () => flag.querySelector(".will-t")!.textContent!.match(/\d\d:\d\d/)![0], canvas = find("canvas");
  const other = (was: string) => `${String((Number(was.slice(0, 2)) + 8) % 24).padStart(2, "0")}${was.slice(2)}`, before = due();
  await click(flag);
  const read = () => find(".gread").textContent!.match(/\d\d:\d\d/)![0], first = read();
  await act(async () => zone.set("Asia/Hong_Kong"));
  expect([due(), read(), find("canvas") === canvas]).toEqual([other(before), other(first), true]);
});

test("when a row or the list is closed the keyboard is back where it was", async () => {
  await open(matter());
  const flag = find(".gflag");
  await click(flag);
  expect(find(".gread")).toBeTruthy();
  await press("Escape");
  expect(document.activeElement).toBe(flag);
  await click(find(".glistb"));
  const line = find(".glist .li");
  await click(line);
  await press("Escape");
  expect(document.activeElement).toBe(line);
  await click(find(".glisth button"));
  expect(document.activeElement).toBe(find(".glistb"));
});

test("where nothing moves by itself there is nothing to watch, and nothing pretends to run", async () => {
  setMoving(false);
  await open(matter());
  expect(find(".gtime button")).toBeNull();
  expect(find(".gtime input")).toBeTruthy();
});

test("the picture makes room when the conversation opens and closes beside it", async () => {
  const convo = Object.assign(document.createElement("div"), { className: "convo" });
  convo.style.position = "sticky";
  document.body.append(convo);
  await open(matter());
  const beside = given.get("frame")![0]!;
  convo.style.visibility = "hidden";
  await act(async () => talk.open.set(false));
  await pass(1_000);
  expect(given.get("frame")![0]).toBeGreaterThan(beside + 100);
});

test("that nothing came of a row is not said, and that part of the graph is missing is", async () => {
  await open([row("alone", "item", "message", 5, { by: "ann" })], { row: "alone" }, { whole: false });
  expect(find(".gmid .gside").textContent).toBe("");
  expect(find(".gnote").textContent).toContain("could not be read");
});

test("a row shows at once with all that is known of it, and its words and the way to its thread when they come", async () => {
  await open(matter(), {}, { silent: "words" });
  await act(async () => go({ row: "aim" }));
  expect(find(".gself h2").textContent).toBe("…");
  expect(find(".gself").textContent).toContain("Nora means to");
  expect([...box.querySelectorAll(".gabout a")].map((a) => a.getAttribute("href"))).toEqual(["/rooms/room"]);
  expect(find(".gacts a")).toBeNull();
  expect(find(".gnote").textContent).toContain("asked for again");
  nora.silent = null;
  await pass(10_000);
  expect(find(".gself h2").textContent).toBe("words of aim");
  expect(find(".gacts a").getAttribute("href")).toBe("/threads/thread-of-aim");
  expect(find(".gnote").textContent).toBe("");
});

test("a message that is opened has the picture that came with it, beside its words", async () => {
  const photo = sampleAttached("photo-3-0");
  await open([row("seen", "item", "message", 1, { by: "ann", text: "look", attached: [photo] })], { row: "seen" });
  expect(find(".gself h2").textContent).toContain("look");
  expect(find<HTMLImageElement>(".gself .came-pic img").alt).toBe(photo.description);
});

test.each([["English", "we could go there ".repeat(20)], ["Chinese", "不如我們去那裏".repeat(14)]])("%s words that take long to read do not stand as a heading, and a few do", async (_, text) => {
  await open([row("long", "item", "message", 1, { by: "ann", text }), row("short", "item", "message", 2, { by: "ann", text: "look" })], { row: "long" });
  expect(find<HTMLElement>(".gself h2").dataset.long).toBe("true");
  await act(async () => go({ row: "short" }));
  expect(find<HTMLElement>(".gself h2").dataset.long).toBeUndefined();
});

test("a story waits at its first step until every word of it was read, and then goes on by itself", async () => {
  await open(matter(), { tell: "aim" }, { silent: "words" });
  const at = () => [...box.querySelectorAll(".greel li button")].findIndex((b) => b.hasAttribute("aria-current"));
  expect(box.querySelectorAll(".greel li")).toHaveLength(5);
  await press("ArrowRight");
  await pass(3_000);
  expect(at()).toBe(0);
  nora.silent = null;
  for (let i = 0; i < 16; i++) await pass(1_000);
  expect(at()).toBeGreaterThan(0);
});

test("a story has all it came from before it begins, however old that is", async () => {
  const old = matter().map((r) => ({ ...r, at: new Date(Date.parse(r.at!) - 200 * 86_400_000).toISOString() }));
  await open(old, { tell: "aim" }, { silent: "words" });
  await pass(10_000);
  expect(find(".greel li")).toBeNull();
  nora.silent = null;
  await pass(60_000);
  await click(find(".greel li button"));
  expect(find(".gsay").textContent).toContain("words of asked");
  expect(box.querySelectorAll(".greel li")).toHaveLength(5);
  expect(nora.ones).toEqual([]);
});

test("a row of a story that may not be seen any more is not told, and the rest of it goes on", async () => {
  await open(matter(), { tell: "aim" }, { silent: "words" });
  nora.rows = nora.rows.filter((r) => r.id !== "agreed");
  nora.silent = null;
  await pass(10_000);
  await pass(100);
  await click(find(".greel li button"));
  expect(box.querySelectorAll(".greel li")).toHaveLength(4);
  await press("ArrowRight");
  expect(find(".gsay").textContent).toContain("words of belief");
});

test("nothing more is said of a row under the hand once it may not be seen", async () => {
  await open(matter(), {}, { silent: "words" });
  find(".gstage").focus();
  await press("ArrowRight");
  expect(find(".ghover").textContent).toContain("Nora means to");
  nora.rows = nora.rows.filter((r) => r.id !== "aim");
  nora.silent = null;
  await pass(10_000);
  expect(find(".ghover")).toBeNull();
});

test("the moment drawn back says that beliefs are shown as they stand now, and now itself does not", async () => {
  await open(matter());
  expect(find(".gpast")).toBeNull();
  const range = find<HTMLInputElement>(".gtime input"), draw = (to: string) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(range, to); range.dispatchEvent(new Event("input", { bubbles: true })); });
  await draw("-0.25");
  await pass(100);
  expect(find(".gpast").textContent).toMatch(/as it stands now/);
  await draw("0");
  await pass(100);
  expect(find(".gpast")).toBeNull();
});

test("with only what she believes and means to do, the page speaks of nothing else", async () => {
  await open(matter().filter((r) => r.kind === "claim" || r.kind === "intention"));
  expect([...box.querySelectorAll(".legend button")].map((b) => b.textContent)).toEqual(["She believes", "She means to do"]);
  expect(find(".ghead p").textContent).not.toMatch(/Stitches/);
  await click(find(".glistb"));
  expect(box.querySelectorAll(".glist .chip")).toHaveLength(2);
});

test("the list finds the words that were read, and says that they are not all of them", async () => {
  await open([...matter(), ...Array.from({ length: 200 }, (_, i) => row(`far-${i}`, "item", "message", 24 * (i / 4 + 2), { by: "ann" }))]);
  await click(find(".glistb"));
  const search = find<HTMLInputElement>(".glist input"), type = (to: string) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, to); search.dispatchEvent(new Event("input", { bubbles: true })); });
  expect(find("#glistpart").textContent).toMatch(/not all of it/);
  await type("words of far-199");
  expect(box.querySelectorAll(".glist .li")).toHaveLength(0);
  await type("words of belief");
  expect([...box.querySelectorAll(".glist .li")].map((l) => l.textContent)).toEqual([expect.stringContaining("words of belief")]);
});

test("what may not be seen any more goes from the page at once", async () => {
  await open(matter(), { row: "belief" });
  expect(find(".gread")).toBeTruthy();
  nora.rows = nora.rows.filter((r) => r.id !== "belief");
  nora.silent = "shapes";
  await act(async () => { void client.resetQueries({ queryKey: ["graph"] }); });
  await pass(100);
  expect(box.textContent).not.toContain("words of");
  nora.silent = null;
  await act(async () => { void client.resetQueries({ queryKey: ["graph"] }); });
  await pass(100);
  expect(box.textContent).not.toContain("words of belief");
  expect(find(".gnote").textContent).toContain("not there");
});

test("the list asks for the words of what it shows and of what comes next, and of nothing else", async () => {
  await open(Array.from({ length: 200 }, (_, i) => row(`said-${i}`, "item", "message", 24 * (i / 4 + 1), { by: "ann" })));
  nora.words = [];
  await click(find(".glistb"));
  await click(find(".glist .chip[aria-pressed=false]"));
  await pass(100);
  expect([...box.querySelectorAll(".glist .li")].map((l) => /words of said-\d+/.test(l.textContent!))).toEqual(Array.from({ length: 60 }, () => true));
  expect(new Set(nora.words.flat())).toEqual(new Set(Array.from({ length: 120 }, (_, i) => `said-${i}`)));
});

test("a sentence that somebody questions says so wherever it stands alone in the picture", async () => {
  await open([row("talk", "item", "message", 30, { by: "ann" }), row("matter", "claim", "situation", 20, { state: "disputed" }), row("doubted", "claim", "fact", 10, { state: "disputed" }), row("held", "claim", "fact", 40, { state: "current" })]);
  expect(find("[data-flag=matter]").textContent).toBe("Questioned: words of matter");
  find(".gstage").focus();
  for (let i = 0; i < 2; i++) await press("+");
  const tags = [...box.querySelectorAll(".gtag")].map((el) => el.textContent);
  expect(tags).toEqual(expect.arrayContaining(["Questioned: words of doubted", "words of held"]));
});

test("a row that is let go of while it is read leaves the page by itself, and a part that is missing is said", async () => {
  await open(matter(), { row: "belief" });
  expect(find(".gself").textContent).toContain("words of belief");
  nora.rows = nora.rows.filter((r) => r.id !== "belief");
  await act(async () => { void client.invalidateQueries(); });
  await pass(200);
  expect(box.textContent).not.toContain("words of belief");
  expect(find(".gnote").textContent).toMatch(/not there/);
  await act(async () => go({ row: "talk" }));
  nora.lacks = ["talk"];
  await act(async () => { void client.invalidateQueries(); });
  await pass(60_000);
  expect(find(".gself").textContent).toContain("A conversation");
  expect(find(".gnote").textContent).toContain("could not be read");
  nora.lacks = [];
  await pass(130_000);
  expect(find(".gnote").textContent).not.toContain("could not be read");
});

test("a belief that is questioned while it is told is not said to be known any more", async () => {
  await open(matter(), { tell: "aim" });
  await act(async () => void find(".greel button").click());
  await click(box.querySelectorAll(".greel li button")[2]!);
  expect(find(".gsay").textContent).toMatch(/Nora knew.*words of belief/);
  nora.rows = nora.rows.map((r) => (r.id === "belief" ? { ...r, state: "disputed" } : r));
  await act(async () => { void client.invalidateQueries({ queryKey: ["graph"] }); });
  await pass(61_000);
  expect(find(".gsay").textContent).toMatch(/questioned.*words of belief/);
  expect(find(".gsay").textContent).not.toContain("knew");
});

/** What stands at the head of a row that is read: what it is, and what it says. */
const headOf = () => [...box.querySelectorAll(".gself .gkind, .gself h2")].map((el) => el.textContent);

test("what a row is and whose stands there at once, and its words when they were read", async () => {
  const seen = async (r: Holding) => {
    await open([r], {}, { silent: "words" });
    await act(async () => go({ row: r.id }));
    const words = headOf();
    await act(async () => root!.unmount());
    return words;
  };
  expect(await seen(row("a", "aggregate", "exchange", 2, { lines: line("cites", "b", "c") }))).toEqual(["A conversation of 2 messages", "…"]);
  expect(await seen(row("c", "item", "reaction", 2, { by: "ann" }))).toEqual(["Ann reacted", "…"]);
  // She does not say which of them were her own.
  expect(await seen(row("d", "item", "reaction", 2))).toEqual(["There was a reaction", "…"]);
  expect(await seen(row("f", "item", "message", 2, { by: "unnamed" }))).toEqual(["Somebody said", "…"]);
  expect(await seen(row("g", "item", "some new kind", 2))).toEqual(["Heard from outside", "…"]);
});

const came = (kind: Holding["attached"][number]["kind"], description: string | null = null) => [{ kind, description, picture: null }];
const sent = (text: string, more: Partial<Holding> = {}) => ({ text, words: "sent" as const, ...more });
test.each<[string, Holding, string[]]>([
  ["a conversation with a name", row("a", "aggregate", "exchange", 2, sent("who comes?", { title: "The harbour walk", lines: line("cites", "b", "c") })), ["A conversation of 2 messages", "The harbour walk"]],
  ["one without", row("a", "aggregate", "exchange", 2, sent("who comes?", { lines: line("cites", "b", "c") })), ["A conversation of 2 messages", "“who comes?”"]],
  ["a reaction", row("a", "item", "reaction", 2, sent("see you at 7", { by: "ann", emoji: "❤️", of: "b" })), ["Ann reacted", "❤️ to “see you at 7”"]],
  ["one to something without words", row("a", "item", "reaction", 2, { by: "ann", emoji: "❤️" }), ["Ann reacted", "❤️ to a message"]],
  ["one in a private chat", row("a", "item", "reaction", 2, { by: "ann", room: null, words: "direct_room" }), ["Ann reacted", "This was in a private chat with Nora. The words stay there."]],
  ["a count", row("a", "aggregate", "count", 2, sent("shall I book it?", { replies: 3, reactions: 1, of: "b" })), ["How people answered Nora", "3 replies and 1 reaction to “shall I book it?”"]],
  ["one of replies alone", row("a", "aggregate", "count", 2, { replies: 1, reactions: 0 }), ["How people answered Nora", "1 reply to what Nora said"]],
  ["an edit", row("a", "item", "edit", 2, sent("at eight, not seven", { by: "ann", of: "b" })), ["Ann changed what they said", "“at eight, not seven”"]],
  ["a page", row("a", "item", "page", 2, sent("example.test/wiki/Peak Tram", { by: "nora" })), ["Nora looked it up", "example.test/wiki/Peak Tram"]],
  ["a post", row("a", "item", "post", 2, sent("home at last", { by: "ann" })), ["Ann posted", "“home at last”"]],
  ["a post without words", row("a", "item", "post", 2, { by: "ann" }), ["Ann posted", "A picture or a film without a caption"]],
  ["a picture nobody described", row("a", "item", "media", 2, { by: "ann", text: null, words: "none", attached: came("image") }), ["Ann shared", "A picture"]],
  ["one that was", row("a", "item", "media", 2, sent("a dog on a beach", { by: "ann", attached: came("image", "a dog on a beach") })), ["Ann shared", "a dog on a beach"]],
  ["a message that is only a voice", row("a", "item", "message", 2, { by: "ann", text: null, words: "none", attached: came("voice") }), ["Ann said", "A voice message"]],
  ["one with words and a file", row("a", "item", "message", 2, sent("the plan", { by: "ann", attached: came("document") })), ["Ann said", "“the plan”"]],
  ["a reaction to a voice message", row("a", "item", "reaction", 2, { by: "ann", emoji: "❤️", of: "b", attached: came("voice") }), ["Ann reacted", "❤️ to this: A voice message"]],
  ["a conversation of pictures", row("a", "aggregate", "exchange", 2, sent("a dog on a beach", { lines: line("cites", "b", "c"), attached: came("image", "a dog on a beach") })), ["A conversation of 2 messages", "a dog on a beach"]],
  ["a message that is only a link", row("a", "item", "message", 2, sent("https://store.example.com/app/730/Night_Boat/?snr=1", { by: "ann" })), ["Ann said", "store.example.com · Night Boat"]],
  ["a link beside words", row("a", "item", "message", 2, sent("this one? https://example.com/x9f3k2ab", { by: "ann" })), ["Ann said", "“this one? example.com”"]],
  ["a pinned message", row("a", "item", "change", 2, sent("the door code is new", { what: "pinned", of: "b" })), ["A message was pinned", "“the door code is new”"]],
  ["a room's name", row("a", "item", "change", 2, sent("Hikers", { what: "room" })), ["What a room is called", "Hikers"]],
  ["a poll", row("a", "aggregate", "object", 2, sent("Which day?", { what: "poll" })), ["A poll", "Which day?"]],
  ["what Nora asked", row("a", "aggregate", "object", 2, sent("Shall I book it?", { what: "question" })), ["Nora asked", "Shall I book it?"]],
])("%s says something of its own", async (_, r, says) => {
  await open([r], { row: "a" });
  expect(headOf()).toEqual(says);
});

/** A conversation of so many messages, one a minute, Ann and Ben in turn, begun so many hours ago. */
const talked = (many: number, ago = 5) => {
  const said = Array.from({ length: many }, (_, i) => row(`m-${i}`, "item", "message", ago - i / 60, { by: i % 2 ? "ben" : "ann" }));
  return [...said, row("talk", "aggregate", "exchange", ago - (many - 1) / 60, sent("words of m-0", { people: [{ id: "ann", name: "Ann" }, ben], lines: line("cites", ...said.map((r) => r.id)) }))];
};
const bubbles = () => [...box.querySelectorAll(".gself .bub")].map((b) => b.textContent);

test("a conversation is read from its first message on, folded after some, with who spoke, how many and from when to when, and each leads to its own row", async () => {
  const home = zone.get();
  onTestFinished(() => zone.set(home));
  zone.set("UTC");
  await open(talked(8, 53), { row: "talk" });
  // The day is said once, above them.
  expect(find(".gself > .small").textContent).toBe("8 messages, Fri 07:00–07:07");
  expect([...box.querySelectorAll(".gabout a")].map((a) => a.textContent)).toEqual(["Ann", "You", "Room"]);
  expect(bubbles()).toEqual([0, 1, 2, 3, 4, 5].map((i) => `words of m-${i}`));
  expect([...box.querySelectorAll(".gself .from")].slice(0, 2).map((p) => p.textContent)).toEqual(["Ann07:00", "You07:01"]);
  // Its messages are what it is, so they are not said again as what it rests on.
  expect(find(".gread > .gside").textContent).toBe("");
  const more = find(".gself .seen-all");
  expect([more.textContent, more.getAttribute("aria-expanded")]).toEqual(["Show all 8", "false"]);
  await click(more);
  expect([bubbles().length, find(".gself .seen-all").getAttribute("aria-expanded")]).toEqual([8, "true"]);
  await click(box.querySelectorAll(".gself .bub")[7]!);
  expect(headOf()).toEqual(["You said", "“words of m-7”"]);
});

test.each([["whole", false], ["only in part", true]])("what is open is read by the picture itself unless Threads was read whole: %s", async (_, partly) => {
  listed = { items: [], error: null, all: true, partly };
  await open([row("hello", "item", "message", 1, { by: "ben" })], {}, { takes: 100 });
  expect(nora.shapes.some((asked) => "open" in asked)).toBe(partly);
});

test("a row opened by its address is read after one answer, long before the picture, and is not read twice", async () => {
  client = memory();
  nora.begin(talked(3));
  Object.assign(nora, { takes: 200, lag: () => 12_000 });
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><GraphPage search={{ row: "talk" }} came="/" /></QueryClientProvider>));
  await pass(190);
  expect(find(".gread")).toBeNull();
  await pass(60);
  expect(headOf()).toEqual(["A conversation of 3 messages", "“words of m-0”"]);
  await pass(300);
  expect(bubbles()).toHaveLength(3);
  expect([find(".glabels"), nora.ones]).toEqual([null, ["talk"]]);
  await pass(15_000);
  expect([!!find(".glabels"), headOf()[1], bubbles().length, nora.ones]).toEqual([true, "“words of m-0”", 3, ["talk"]]);
});

test("the address of a row that only held another leads to that one", async () => {
  await open(matter().filter((r) => r.id !== "talk"), { row: "talk" }, { instead: { talk: "asked" } });
  expect([headOf(), find(".gnote").textContent]).toEqual([["Ann said", "“words of asked”"], ""]);
});

test("that something was taken back is no row of the list, and a conversation there says how much was said", async () => {
  await open([...matter(), row("sorry", "item", "removal", 1, { by: "ann" })]);
  await click(find(".glistb"));
  const says = [...box.querySelectorAll(".glist .li")].map((l) => l.textContent!);
  expect(says).toHaveLength(6);
  expect(says.filter((w) => w.includes("A conversation of 2 messages"))).toHaveLength(1);
});

test("a row that may rest on more than one answer can name says so, and any other does not", async () => {
  const many = Array.from({ length: 70 }, (_, i) => row(`m-${i}`, "item", "message", 5 + i / 100, { by: "ann" }));
  await open([...many, row("long", "claim", "fact", 4, { state: "current", lines: line("cites", ...many.map((r) => r.id)) }), ...matter()], { row: "long" });
  const side = () => find(".gread > .gside").textContent;
  expect(side()).not.toContain("more than can be shown");
  await click(find(".gread > .gside .seen-all"));
  expect(side()).toContain("more than can be shown");
  expect(find(".gnote").textContent).toBe("");
  await act(async () => go({ row: "belief" }));
  await pass(100);
  expect(side()).not.toContain("more than can be shown");
});

test("that there is nothing is said only once all was looked through", async () => {
  await open([row("spring", "item", "message", 24 * 200, { by: "ann" })], {}, { takes: 3_500 });
  // The last months are read four parts at a time, and then it is asked whether there is anything before them.
  expect(find(".ghead [role=status]").textContent).toContain("Reading the last two months");
  await pass(7_500);
  expect(find(".ghead [role=status]").textContent).toContain("Reading further back");
  // With nothing to look at, nothing is there to press.
  expect(box.querySelectorAll(".gtop, .gtime, .legend, .glabels")).toHaveLength(0);
  await pass(20_000);
  expect(find(".ghead [role=status]")).toBeNull();
  expect(find(".gtop")).toBeTruthy();
  await act(async () => root!.unmount());
  await open([]);
  await pass(20_000);
  expect(find(".ghead [role=status]").textContent).toContain("What is said in your rooms becomes a stitch here");
});

test("where something was not read it is never said that there is nothing, nor that more is read when none is", async () => {
  const said = () => [find(".ghead [role=status]")?.textContent, find(".gnote").textContent];
  const missing = "Part of this could not be read, so some of it is missing here.";
  await open([], {}, { whole: false });
  await pass(20_000);
  expect(said()).toEqual([undefined, missing]);
  await act(async () => root!.unmount());
  // What is further back is not for them.
  await open([row("spring", "item", "message", 24 * 200, { by: "ann" })], {}, { shut: 24 * 91 });
  await pass(20_000);
  expect(said()).toEqual([undefined, missing]);
  await act(async () => root!.unmount());
  await open([row("spring", "item", "message", 24 * 200, { by: "ann" })], {}, { takes: 3_500 });
  await pass(7_500);
  nora.silent = "shapes";
  await pass(4_000);
  expect(said()).toEqual([undefined, expect.stringContaining("can't be read right now")]);
});

test("of what was said in a direct room, by Nora too, it is said only that it was", async () => {
  const seen = async (by: string) => {
    await open([row("a", "item", "message", 2, { by, room: null, text: null, words: "direct_room" })], { row: "a" });
    const words = [...box.querySelectorAll(".gself .gkind, .gself h2")].map((el) => el.textContent);
    await act(async () => root!.unmount());
    return words;
  };
  const there = "This was in a private chat with Nora. The words stay there.";
  expect(await seen("ben")).toEqual([expect.stringContaining("said"), there]);
  expect(await seen("nora")).toEqual(["Nora said", there]);
});

test("until the first rows are there the page says that they are being read, and when they cannot be read only that", async () => {
  const many = Array.from({ length: 300 }, (_, i) => row(`said-${i}`, "item", "message", 1 + i / 10, { by: "ann" }));
  await open(many, {}, { takes: 5_000 });
  expect(find(".ghead [role=status]").textContent).toContain("Reading the last two months");
  await pass(2_000);
  expect(find(".ghead").textContent).toContain("Stitches are what happened");
  await act(async () => root!.unmount());
  await open(many, {}, { silent: "shapes" });
  expect([find(".ghead").textContent, find(".gnote").textContent]).toEqual(["What Nora holds", expect.stringContaining("can't be read right now")]);
});

const type = async (to: string) => {
  const search = find<HTMLInputElement>(".glist input");
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, to); search.dispatchEvent(new Event("input", { bubbles: true })); });
};
const lines = () => [...box.querySelectorAll(".glist .li")].map((l) => l.textContent);
const card = () => find(".ghover").style;

test("the list starts with every kind, and a name finds what is about that person", async () => {
  await open([row("said", "item", "message", 3, { by: "ann" }), row("moving", "claim", "fact", 2, { state: "current", people: [{ id: "ravi", name: "Ravi" }] })]);
  await click(find(".glistb"));
  expect(box.querySelectorAll(".glist .chip[aria-pressed=true]")).toHaveLength(0);
  expect(lines()).toHaveLength(2);
  await type("ravi");
  expect(lines()).toEqual([expect.stringContaining("words of moving")]);
  await type("nobody at all");
  expect(find(".glist").textContent).toContain("Nothing here has those words");
});

test("a name finds a row whose words are not there yet", async () => {
  await open([row("late", "claim", "fact", 2, { state: "current", people: [{ id: "ravi", name: "Ravi" }] })], {}, { silent: "words" });
  await click(find(".glistb"));
  await type("Ravi");
  expect(lines()).toHaveLength(1);
});

/** Something said lately, by somebody long ago, and something at the very start. */
const longAgo = () => [row("today", "item", "message", 2, { by: "ann" }), row("hers", "item", "message", 24 * 130, { by: "cleo", people: [{ id: "cleo", name: "Cleo" }] }), row("first", "item", "message", 24 * 350, { by: "ann" })];

test("a person of whom nothing lately is there has it looked for further back, and that there is nothing is said only once all was read", async () => {
  const says = () => find(".gonly > span:not(.av)").textContent;
  await open(longAgo());
  nora.takes = 2_000;
  await act(async () => go({ who: "cleo" }));
  await pass(500);
  expect(says()).toMatch(/: nothing so far, reading further back…$/);
  await pass(20_000);
  expect(says()).toBe("Only Cleo");
  await act(async () => go({ room: "no such room" }));
  await pass(500);
  expect(says()).toMatch(/: nothing so far, reading further back…$/);
  await pass(60_000);
  expect(says()).toMatch(/: nothing here$/);
});

test("a search that finds nothing goes further back by itself, and the list says how far back it goes", async () => {
  await open(longAgo());
  await click(find(".glistb"));
  expect(find("#glistpart").textContent).toMatch(/the list goes back to \d+ \w+/);
  nora.takes = 2_000;
  await type("Cleo");
  await pass(500);
  expect(find(".glist").textContent).toContain("Nothing so far. Reading further back…");
  await pass(20_000);
  expect([lines().length, find(".glist").textContent]).toEqual([1, expect.not.stringContaining("Nothing")]);
  await type("zebra");
  await pass(500);
  expect(find(".glist").textContent).not.toContain("Nothing here has those words");
  // It rests only for whoever writes, not between one part and the next, or the words would come and go.
  const said = new Set<string>();
  for (let i = 0; i < 80; i++) { await pass(100); said.add(find(".glist > [role=status]").textContent!); }
  expect([...said]).toEqual(["Nothing so far. Reading further back…", "Nothing here has those words."]);
  await pass(60_000);
  expect(find(".glist").textContent).toContain("Nothing here has those words");
  expect(find("#glistpart").textContent).not.toContain("goes back to");
});

test("where it cannot go further back, a search says how far it looked and leaves the way back open", async () => {
  await open(longAgo(), {}, { shut: 24 * 61 });
  await click(find(".glistb"));
  await type("zebra");
  await pass(5_000);
  expect(find(".glist").textContent).toMatch(/Nothing since \d+ \w+/);
  expect(find(".glist > .b").textContent).toBe("Read further back");
  // Once it can be read again, the button that was pressed stays while it is.
  nora.shut = Infinity;
  nora.takes = 5_000;
  await pass(61_000);
  await click(find(".glist > .b"));
  expect([find(".glist > .b").getAttribute("aria-disabled"), document.activeElement]).toEqual(["true", find(".glist > .b")]);
});

test("a search that finds its words once they come reads nothing further back", async () => {
  await open([...longAgo(), row("plan", "claim", "fact", 24 * 50, { state: "current", text: "The blue tent" })]);
  // The words are still on their way when somebody searches for them.
  nora.takes = 3_000;
  await click(find(".glistb"));
  nora.shapes = [];
  await type("tent");
  expect(lines()).toEqual([]);
  await pass(5_000);
  expect([lines().length, nora.shapes.length]).toEqual([1, 0]);
});

test("where a part could not be read a search does not say that there is nothing", async () => {
  await open(longAgo(), {}, { whole: false });
  await click(find(".glistb"));
  await type("zebra");
  await pass(60_000);
  expect(find(".glist > [role=status]").textContent).toBe("Part of this could not be read, so some of it is missing here.");
});

test("a row from before what was read opens by its address", async () => {
  await open(longAgo(), { row: "hers" });
  expect(find(".gself").textContent).toContain("Cleo");
  expect(find(".gmiss")).toBeNull();
});

test("a list whose chosen kind has gone does not say that nothing matches words nobody typed", async () => {
  await open(matter());
  await click(find(".glistb"));
  await click([...box.querySelectorAll(".glist .chip")].find((c) => c.textContent === "She believes")!);
  nora.rows = nora.rows.filter((r) => r.kind !== "claim");
  await act(async () => { void client.invalidateQueries(); });
  await pass(61_000);
  expect(lines()).toEqual([]);
  expect(find(".glist").textContent).not.toContain("Nothing here has those words");
});

test("where nothing can hover, the list takes the keyboard, and its button keeps a name", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  await open(matter());
  expect(find(".glistb").getAttribute("aria-label")).toBe("Read as a list");
  await click(find(".glistb"));
  expect(document.activeElement).toBe(find(".glist h2"));
  await press("Escape");
  expect(find(".glist")).toBeNull();
});

test("a kind under the pointer is lit while it is there, and a press keeps it lit", async () => {
  await open(matter());
  const chip = find(".legend button"), pressed = () => chip.getAttribute("aria-pressed");
  const pointer = (type: string, related: Element) => act(async () => void chip.dispatchEvent(new MouseEvent(type, { bubbles: true, relatedTarget: related })));
  await pointer("pointerover", document.body);
  expect(pressed()).toBe("false");
  await click(chip);
  await pointer("pointerout", document.body);
  expect(pressed()).toBe("true");
  await click(chip);
  expect(pressed()).toBe("false");
});

test("however a telling is left, all of the picture shows again", async () => {
  await open(matter());
  await act(async () => go({ tell: "aim" }));
  await pass(8_000);
  // As the way back of a browser does: the address changes, and nothing on the page is pressed.
  await act(async () => go({}));
  await pass(4_000);
  expect(find(".gpast")).toBeNull();
});

test("escape leaves a telling though the keyboard has left it", async () => {
  await open(matter(), { tell: "aim" });
  (document.activeElement as HTMLElement).blur();
  await press("Escape");
  expect(find(".gtell")).toBeNull();
});

test("a long message in a telling is marked to be set smaller", async () => {
  await open(matter().map((r) => (r.id === "asked" ? { ...r, text: "so long ".repeat(30) } : r)), { tell: "aim" });
  expect(find(".gwords").dataset.long).toBe("true");
  await press("ArrowRight");
  expect(find(".gwords").dataset.long).toBeUndefined();
});

test("that a row is not there can be closed", async () => {
  await open(matter(), { row: "nobody" });
  expect(find(".gnote").textContent).toContain("not there");
  await click(find(".gnote button"));
  expect(find(".gnote").textContent).toBe("");
});

test("while it reads further back the list says so", async () => {
  await open([row("today", "item", "message", 2, { by: "ann" }), row("old", "item", "message", 24 * 100, { by: "ann" })]);
  await click(find(".glistb"));
  nora.takes = 5_000;
  const older = () => find(".glist > .b");
  await click(older());
  expect([older().textContent, older().getAttribute("aria-disabled")]).toEqual(["Reading further back…", "true"]);
});

test("a row opens at its top, however far down the one before it was read", async () => {
  await open(matter(), { row: "belief" });
  Object.defineProperty(find(".gread"), "scrollTop", { value: 300, writable: true });
  await act(async () => go({ row: "aim" }));
  expect(find(".gread").scrollTop).toBe(0);
});

test("the words beside a row go where the picture takes it, and are not said of a row that left the page", async () => {
  const convo = Object.assign(document.createElement("div"), { className: "convo" });
  convo.style.position = "sticky";
  document.body.append(convo);
  await open(matter());
  find(".gstage").focus();
  await press("ArrowRight");
  const was = card().transform;
  convo.style.visibility = "hidden";
  await act(async () => talk.open.set(false));
  await pass(1_000);
  expect(card().transform).not.toBe(was);
  expect(card().visibility).toBe("");
  // The conversation now lies over nearly all of it.
  vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockImplementation(function (this: HTMLElement) { return this.classList.contains("convo") ? new DOMRect(40, 0, 1400, 900) : new DOMRect(0, 0, 1440, 900); });
  convo.style.visibility = "";
  await act(async () => talk.open.set(true));
  await pass(1_000);
  expect(card().visibility).toBe("hidden");
});

test("where there is no room side by side the page is marked so, for what is read and for the list apart", async () => {
  const rail = Object.assign(document.createElement("div"), { className: "rail" }), convo = Object.assign(document.createElement("div"), { className: "convo" });
  rail.style.position = convo.style.position = "sticky";
  document.body.append(rail, convo);
  let width = 1280;
  vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockImplementation(function (this: HTMLElement) {
    if (this.classList.contains("rail")) return new DOMRect(0, 0, 258, 800);
    if (this.classList.contains("convo")) return new DOMRect(width - 390, 0, 390, 800);
    return this.classList.contains("glist") ? new DOMRect(268, 10, 340, 780) : new DOMRect(0, 0, width, 800);
  });
  await open(matter());
  const marks = () => [find(".graph").hasAttribute("data-slim"), find(".graph").hasAttribute("data-tight")];
  expect(marks()).toEqual([false, false]);
  await click(find(".glistb"));
  expect(marks()).toEqual([false, true]);
  width = 1100;
  await act(async () => talk.open.set(false));
  await act(async () => talk.open.set(true));
  expect(marks()).toEqual([true, true]);
});

test("the wheel moves the picture from under the pointer, and nothing is said of a row that is not there", async () => {
  await open(matter());
  find(".gstage").focus();
  await press("ArrowRight");
  expect(find(".ghover")).toBeTruthy();
  await act(async () => void find(".gstage").dispatchEvent(new WheelEvent("wheel", { clientX: 2, clientY: 2, deltaY: -100, bubbles: true, cancelable: true })));
  await pass(1_000);
  expect(find(".ghover")).toBeNull();
});

test("coming nearer by keyboard keeps the row that was walked to where it is", async () => {
  await open([...matter(), row("first", "item", "message", 24 * 55, { by: "ann" }), row("far", "intention", "achieve", 1, { state: "open", due_at: hours(24 * 80) })]);
  find(".gstage").focus();
  await press("ArrowRight");
  const across = () => Number(/translate\(([-\d.]+)px/.exec(card().transform)![1]), was = across();
  await press("+");
  expect(across()).toBeCloseTo(was, 0);
});

test("where nothing can be drawn a row is still laid out for the room there is", async () => {
  const sized = new Set<() => void>();
  vi.stubGlobal("ResizeObserver", class {
    private readonly again = new Set<() => void>();
    constructor(private readonly call: (all: { target: Element }[]) => void) {}
    observe(target: Element) { const say = () => this.call([{ target }]); sized.add(say); this.again.add(say); say(); }
    disconnect() { this.again.forEach((say) => sized.delete(say)); }
    unobserve() {}
  });
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue(null);
  await open(matter(), { row: "belief" });
  expect([find(".graph").hasAttribute("data-gone"), find(".graph").hasAttribute("data-slim")]).toEqual([true, false]);
  vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockReturnValue(new DOMRect(0, 0, 390, 844));
  await act(async () => sized.forEach((call) => call()));
  expect(find(".graph").hasAttribute("data-slim")).toBe(true);
});

test("the title stands from the first moment until the eye comes near or a row is opened, and what the marks are is said once all lies still", async () => {
  // What shows them is one rule of the styles.
  const css = readFileSync(join(import.meta.dirname, "../styles.css"), "utf8"), shows = /^(\.graph.*\.ghead.*) \{ opacity: 1;/m.exec(css)![1]!;
  const shown = () => [".ghead", ".legend"].map((what) => !!find(what)?.matches(shows));
  const seen: boolean[] = [];
  const pictures = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation(((draw: FrameRequestCallback) => setTimeout(() => { draw(performance.now()); seen.push(shown()[0]!); }, 16)) as never);
  await open(matter(), {}, { takes: 300 });
  pictures.mockRestore();
  expect([seen.length > 50, seen.every(Boolean), shown()]).toEqual([true, true, [true, true]]);
  find(".gstage").focus();
  for (let i = 0; i < 6; i++) await press("+");
  expect(shown()).toEqual([false, false]);
  await click(find("[aria-label='Show all of it']"));
  await pass(3_000);
  expect(shown()).toEqual([true, true]);
  await act(async () => go({ row: "belief" }));
  await pass(100);
  expect(shown()).toEqual([false, false]);
});

test("a note of hers is called by its name, tells the rest where it is opened, and is found by all it says", async () => {
  const text = "The cover was sent on Monday; the ferry company has yet to approve it.";
  await open([
    row("release", "claim", "fact", 3, { text, title: "Release 8.0.3", summary: "It waits for the client.", attribute: "status", value: "Waiting for approval" }),
    row("said", "item", "message", 5, { by: "ann", text: "sent it, fingers crossed; let us see" }),
  ], { row: "release" });
  await pass(600);
  expect(find(".gself h2").textContent).toBe("Release 8.0.3");
  expect([...box.querySelectorAll(".gself .noted")].map((p) => [p.textContent, !!p.closest("details")])).toEqual([["It waits for the client.", false], [text, true]]);
  expect(find(".gself").textContent).toContain("Status: Waiting for approval");
});

test("the address keeps whose rows are looked at, the list has only those, and a press leads back to all of them", async () => {
  await open([row("said", "item", "message", 30, { by: "ann" }), row("wrote", "item", "message", 3, { by: "ben" })], { who: "ann" });
  expect(find(".gonly").textContent).toBe("Only Ann");
  expect(find<HTMLAnchorElement>(".gonly a").getAttribute("href")).toBe("/people/ann");
  await click(find(".glistb"));
  expect(lines()).toEqual([expect.stringContaining("words of said")]);
  await click(find(".gonly button"));
  expect([find(".gonly"), lines().length]).toEqual([null, 2]);
  // The list stands by days, the newest first, each under its name.
  expect([...box.querySelectorAll(".glist h3")].map((h) => h.textContent)).toEqual(["Today", "Yesterday"]);
  await click(find(".glist .facepick button[aria-label='Only Ann']"));
  expect([find(".gonly")?.textContent, lines().length]).toEqual(["Only Ann", 1]);
});
