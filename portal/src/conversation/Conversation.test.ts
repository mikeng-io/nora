import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";

type Item = { id: string; author: "person" | "nora"; text: string | null; sent_at?: string; spoken?: "settled" | "cut_off"; camera?: boolean; files?: number | object[]; answer?: { state: string; step?: string; waits_for?: string } | null; reply_to?: Op["reply_to"]; about?: { kind: string; id: string; name: string | null } };
type Op = { text: string; attachments?: { key: string; name: string | null; voice: boolean }[]; about?: { kind: string; id: string }; reply_to: { message_id: string; part: string | null } | null };
let root: Root | undefined;
/** Whether nothing can be read of her just now, and what is wrong with her parts. */
/** And whether there are earlier lines, which cannot be read. */
let down = false, before = false, ill: [id: string, state: string][] = [];
/** What else can be read of her, by its path, and what was asked for. */
let more: Record<string, object[] | object | "ill" | "never"> = {}, asked: string[] = [];
/** The files that were sent to her, and what she answers to the nth. */
let puts: { key: string; digest: string; bytes: string }[] = [], holds: (nth: number) => [status: number, body: object] = () => [200, {}];
/** A file of a line, as Nora reads it back. */

const attached = (kind: string, media_type = "image/png", name: string | null = "a.png", key = `k-${name}`) => ({ id: `f-${key}`, kind, name, sent_at: "2026-12-20T09:00:00Z", blob: { key, hash: key.padEnd(64, "0"), media_type, size: 1_000, width: null, height: null } });

/** The conversation on a page, over a room of these lines; `takes` is her outcome for a message. */
async function page(room: Item[], takes: (op: Op, nth: number) => string = () => "complete") {
  const from = { source: "t", complete: true, failed: [] }, posts: Op[] = [];
  vi.stubGlobal("fetch", async (r: Request) => {
    const answer = (body: object, status = 200) => new Response(JSON.stringify({ when: new Date().toISOString(), from, ...body }), { status, headers: { "Content-Type": "application/json" } });
    if (r.method === "POST") {
      const op = (await r.json()) as Op, outcome = takes(op, posts.push(op));
      return answer({ outcome, payload: outcome === "complete" ? { id: "op", kind: "message", subject: `m${posts.length}`, outcome: "complete", recorded_at: "w" } : null });
    }
    if (r.method === "PUT") {
      const key = new URL(r.url).pathname.split("/").at(-1)!, nth = puts.push({ key, digest: r.headers.get("Content-Digest")!, bytes: await r.text() });
      const [status, body] = holds(nth);
      return answer(status === 200 ? { outcome: "ok", payload: attached("file", "image/png", null, key).blob } : body, status);
    }
    if (r.url.endsWith("/system/health") && ill.length) return answer({ outcome: "ok", payload: { items: ill.map(([id, state]) => ({ id, state, reason: null, since: null, last_event_at: null, recorded_since: null })), order: "id", complete: true, next_cursor: null } });
    if (down || r.url.includes("cursor=")) return answer({ outcome: "unavailable", payload: null }, 503);
    const path = new URL(r.url).pathname.replace("/v1/", ""), found = more[path];
    asked.push(path);
    if (found === "never") return new Promise<Response>(() => {});
    if (found === "ill") return answer({ outcome: "unavailable", payload: null }, 503);
    if (found) return answer({ outcome: "ok", payload: Array.isArray(found) ? { items: found, order: "x", complete: true, next_cursor: null } : found });
    if (!path.endsWith("graph/messages")) return answer({ outcome: "nothing_found", payload: null });
    const items = room.map(({ files = 0, answer: stands = null, reply_to = null, ...l }, i) => ({ sent_at: new Date(1_700_000_000_000 + i * 60_000).toISOString(), ...l, platform: "portal", reply_to, answer: stands, attachments: typeof files === "number" ? Array.from({ length: files }, (_, n) => attached("image", "image/png", `${n}.png`)) : files }));
    return answer({ outcome: "ok", payload: { items: items.reverse(), order: "x", complete: true, next_cursor: before ? "c" : null } });
  });
  const { default: Conversation } = await import("./Conversation");
  const { session } = await import("../shell/session");
  const { writtenBy } = await import("./unsent");
  session.set({ ...session.get(), sure: true });
  writtenBy("a");
  const router = createRouter({ routeTree: createRootRoute({ staticData: { called: "Nora" }, component: () => createElement(Conversation, { onClose: () => {} }) }), history: createMemoryHistory() });
  const el = document.body.appendChild(document.createElement("div")), client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  root = createRoot(el);
  await act(async () => { await router.load(); root!.render(createElement(QueryClientProvider, { client }, createElement(RouterProvider, { router: router as never }))); });
  const settled = (is: () => void) => act(async () => vi.waitFor(is));
  await settled(() => expect(el.querySelectorAll(".m").length).toBeGreaterThanOrEqual(room.length));
  const line = (words: string) => [...el.querySelectorAll<HTMLElement>(".m")].findLast((m) => m.textContent!.includes(words))!;
  const press = (within: HTMLElement, name: string) => act(async () => [...within.querySelectorAll("button")].find((b) => (b.ariaLabel ?? b.getAttribute("aria-label") ?? b.textContent) === name)!.click());
  const buttons = (within: HTMLElement) => [...within.querySelectorAll("button")].map((b) => b.getAttribute("aria-label") ?? b.textContent);
  const say = (text: string) => act(async () => {
    const box = el.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(box, text);
    box.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
    el.querySelector<HTMLButtonElement>(".comp .b.pri")!.click();
  });
  const { talk } = await import("./state");
  const reread = () => act(async () => { await client.refetchQueries({ queryKey: ["portal-lines"] }); });
  return { el, posts, settled, line, press, buttons, say, talk, reread };
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const Watch = class { observe() {} unobserve() {} disconnect() {} };
  vi.stubGlobal("ResizeObserver", Watch);
  vi.stubGlobal("IntersectionObserver", Watch);
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  Element.prototype.scrollTo = Element.prototype.scrollIntoView = () => {};
  Object.defineProperty(navigator, "locks", { configurable: true, value: { request: (_: string, __: unknown, work: () => Promise<void>) => work() } });
  // The one that vitest puts there cannot read what jsdom holds.
  [URL.createObjectURL, URL.revokeObjectURL] = [() => "blob:x", () => {}];
  localStorage.clear();
  down = before = false;
  ill = [];
  [more, asked] = [{}, []];
  [puts, holds] = [[], () => [200, {}]];
});
// A file still on its way ends with its writer, or it would be noted on the device in the middle of the next test.
afterEach(async () => { vi.restoreAllMocks(); const { writtenBy } = await import("./unsent"); await act(async () => { root?.unmount(); writtenBy(null); }); document.body.replaceChildren(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

test("a line of hers is answered by its button, unless she said nothing in it", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine." }, { id: "2", author: "nora", text: null, files: 1 }]);
  expect(c.buttons(c.el.querySelectorAll<HTMLElement>(".m")[1]!)).toEqual(["Open large: 0.png"]);
  // The time beside her words is not hers to be quoted.
  expect(c.line("Monday").querySelector(".from")!.getAttribute("data-aui-quote-selectable")).toBe("false");
  await c.press(c.line("Monday"), "Reply to this");
  await c.say("why nine?");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "why nine?", reply_to: { message_id: "1", part: null } }]));
});

test("said again, a refused answer to her goes without her line, and one not allowed just then goes with it", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine." }], (_, nth) => (nth === 1 ? "denied" : nth === 2 ? "rejected" : "complete"));
  await c.press(c.line("Monday"), "Reply to this");
  await c.say("why nine?");
  await c.settled(() => expect(c.buttons(c.line("why nine?"))).toContain("Send again"));
  await c.press(c.line("why nine?"), "Send again");
  await c.settled(() => expect(c.buttons(c.line("why nine?"))).toContain("Send it without the reply"));
  await c.press(c.line("why nine?"), "Send it without the reply");
  await c.settled(() => expect(c.posts.map((o) => o.reply_to?.message_id ?? null)).toEqual(["1", "1", null]));
});

test("where no answer will come it is said, and the last thing said can be asked again, once", async () => {
  const c = await page([{ id: "1", author: "person", text: "first", answer: { state: "ended" } }, { id: "2", author: "person", text: "second", answer: { state: "ended" } }]);
  expect(c.line("first").textContent).toContain("No answer to this");
  expect(c.buttons(c.line("first"))).toEqual([]);
  await c.press(c.line("second"), "Ask again");
  expect(c.buttons(c.el)).not.toContain("Ask again");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "second" }]));
});

test("the words that a message asked her to say elsewhere stand under the last thing said on it, and nowhere else", async () => {
  const draft = (id: string, message: string | null, text: string) => ({ id, message, text, said_as: "Ines", room: { id: "r", name: "Sunday hikers" }, platform: "signal", state: "waiting", reason: null, made_at: "2026-12-20T08:00:00Z", until: "2999-01-01T09:00:00Z", approved_at: null, settled_at: null });
  more["graph/drafts"] = [draft("d", "1", "I'll be late."), draft("e", null, "Asked for in another chat.")];
  more["graph/drafts/d"] = (more["graph/drafts"] as object[])[0]!;
  const c = await page([{ id: "1", author: "person", text: "tell them" }, { id: "2", author: "nora", text: "Look it over." }, { id: "3", author: "nora", text: "It waits for you." }, { id: "4", author: "person", text: "thanks" }]);
  await c.settled(() => expect([...c.el.querySelectorAll("blockquote")].map((b) => [b.textContent, b.closest(".m") === c.line("It waits for you.")])).toEqual([["Ines: I'll be late.", true]]));
  expect(c.buttons(c.line("It waits"))).toContain("Send it");
});

test("that words for a room cannot be read is said once, and only where some may wait for a yes", async () => {
  const at = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString(), notes = (el: HTMLElement) => [...el.querySelectorAll(".note.bad")].map((n) => n.textContent);
  const asks: Item[] = [{ id: "1", author: "person", text: "tell them", sent_at: at(2) }, { id: "2", author: "nora", text: "Look it over.", sent_at: at(1) }];
  const shown = async (room: Item[]) => { const c = await page(room); await c.settled(() => expect(asked).toContain("graph/drafts")); await act(async () => void (await new Promise((r) => setTimeout(r)))); return c; };
  more["graph/drafts"] = "ill";
  const c = await shown(asks);
  await c.settled(() => expect(notes(c.el)).toEqual([expect.stringContaining("Words waiting for your yes")]));
  expect(c.line("Look it over.").compareDocumentPosition(c.el.querySelector(".note.bad")!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  // Those of long ago wait no more, and what she has not answered holds none yet.
  for (const room of [asks.map((l) => ({ ...l, sent_at: at(30) })), asks.slice(0, 1)]) {
    await act(async () => root!.unmount());
    asked = [];
    expect(notes((await shown(room)).el)).toEqual([]);
  }
  // Where Nora makes none she reads as having none, or has no route for them.
  await act(async () => root!.unmount());
  [more["graph/drafts"], asked] = [[], []];
  expect(notes((await shown(asks)).el)).toEqual([]);
});

const toHer: Item = { id: "2", author: "person", text: "why?", answer: { state: "ended" }, reply_to: { message_id: "1", part: "at nine" } };
test("asked again, a message still answers the words of hers that it answered", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine." }, toHer]);
  await c.press(c.line("why?"), "Ask again");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "why?", reply_to: { message_id: "1", part: "at nine" } }]));
});

test.each([
  ["an answered one", { text: "hello", answer: { state: "answered" } }],
  ["one she has", { text: "hello", answer: { state: "waiting" } }],
  ["one without words", { text: null, files: 1, answer: { state: "ended" } }],
  ["one to words of hers that were not read", { ...toHer }],
])("%s cannot be asked again", async (_, item) => {
  const c = await page([{ id: "3", author: "person", ...item }]);
  expect(c.buttons(c.el)).not.toContain("Ask again");
});

test("she is shown at work on what she has, and nothing is shown where it is not known", async () => {
  const c = await page([{ id: "1", author: "person", text: "hello", answer: { state: "working" } }]);
  expect(c.el.querySelector(".working")!.textContent).toContain("Nora is on it");
  await act(async () => root!.unmount());
  const other = await page([{ id: "1", author: "person", text: "hello", answer: { state: "unknown" } }]);
  expect(other.el.querySelector(".working")).toBeNull();
  expect(other.line("hello").textContent).not.toContain("No answer");
});

/** The step in words, as it is seen and as it is read out. */
const stepOf = (el: HTMLElement) => { const at = el.querySelector(".working"); return at && [at.querySelector(".stepword")!.textContent, at.querySelector(".sr:not([role])")?.textContent ?? at.querySelector(".sr")!.textContent]; };
const aloud = (el: HTMLElement) => el.querySelector(".working [role=status]")!.textContent;
const twice = (words: string) => [words, words];
test("the step comes with the line it is about, stands as long as she says so, and goes with her answer", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  const asks: Item = { id: "1", author: "person", text: "hello", answer: { state: "working", step: "looking" } }, room = [asks], c = await page(room);
  const now = async (answer: Item["answer"], ms = 0) => { asks.answer = answer; await c.reread(); await act(async () => void (await vi.advanceTimersByTimeAsync(ms))); return stepOf(c.el); };
  expect(stepOf(c.el)).toEqual(twice("Looking it up"));
  expect(await now(asks.answer, 180_000)).toEqual(twice("Looking it up"));
  expect(await now({ state: "working", step: "drafting" }, 10)).toEqual(twice("Saying it in the room"));
  // Those that come at once are not flashed by: the first is still being read, and then only the last follows.
  expect(await now({ state: "working", step: "writing" }, 100)).toEqual(twice("Saying it in the room"));
  expect(await now({ state: "working", step: "reading" }, 100)).toEqual(twice("Saying it in the room"));
  await act(async () => void (await vi.advanceTimersByTimeAsync(600)));
  expect(stepOf(c.el)).toEqual(twice("Reading"));
  // What was already over when it could have been shown is not shown after all.
  expect(await now({ state: "working", step: "looking" }, 100)).toEqual(twice("Reading"));
  expect(await now({ state: "working", step: "reading" }, 1_000)).toEqual(twice("Reading"));
  // Only that she is on it is said aloud, whichever step it is.
  expect(aloud(c.el)).toBe("Nora is on it");
  expect(await now({ state: "working" }, 800)).toEqual(twice("Nora is on it"));
  expect(await now({ state: "working", step: "writing" }, 800)).toEqual(twice("Writing"));
  expect(aloud(c.el)).toBe("Nora is on it");
  // Her answer waits for nothing, and a word that was left behind is not shown beside it.
  room.push({ id: "2", author: "nora", text: "Hello." });
  expect(await now({ state: "answered", step: "writing" })).toBeNull();
  vi.useRealTimers();
});

test("a step's letters are held together by their words, and what is a whole sentence is written as one, so that either ends its lines where words do", async () => {
  const c = await page([{ id: "1", author: "person", text: "hello", answer: { state: "working", step: "drafting" } }]), word = () => c.el.querySelector(".stepword")!;
  expect([[...word().children].map((x) => x.textContent), word().textContent]).toEqual([["Saying", "it", "in", "the", "room"], "Saying it in the room"]);
  // The wave goes through all of it, and the space between two words takes its turn too.
  expect([...c.el.querySelectorAll<HTMLElement>(".stepword > span > span")].map((x) => Number(x.style.getPropertyValue("--n"))).slice(4, 8)).toEqual([4, 5, 7, 8]);
  await act(async () => root!.unmount());
  const other = await page([{ id: "1", author: "person", text: "hello", answer: { state: "waiting", waits_for: "model" } }]), says = other.el.querySelector(".stepword")!;
  expect([says.children.length, says.textContent]).toEqual([0, "Nora can't answer yet, because nobody has given her a model. Your message waits for her."]);
});

test("a word is not held over to the next message, and one the portal has no words for is told as none", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  const first: Item = { id: "1", author: "person", text: "hello", answer: { state: "working", step: "looking" } }, next: Item = { id: "2", author: "person", text: "and?", answer: { state: "waiting" } };
  const c = await page([first, next]), reread = async () => { await c.reread(); await act(async () => void (await vi.advanceTimersByTimeAsync(50))); };
  first.answer = { state: "working", step: "writing" };
  await reread();
  first.answer = { state: "answered" };
  await reread();
  expect(stepOf(c.el)).toEqual(twice("Nora has your message"));
  next.answer = { state: "working", step: "dreaming" };
  await reread();
  await act(async () => void (await vi.advanceTimersByTimeAsync(800)));
  expect(stepOf(c.el)).toEqual(twice("Nora is on it"));
  vi.useRealTimers();
});

test("that earlier lines cannot be read does not hide what she is at", async () => {
  before = true;
  const c = await page([{ id: "1", author: "person", text: "hello", answer: { state: "working", step: "looking" } }]);
  await c.press(c.el, "Earlier");
  await c.settled(() => expect(c.el.querySelector(".talkin > .note")).not.toBeNull());
  expect(stepOf(c.el)).toEqual(twice("Looking it up"));
});

test("while she cannot be read, or there is no way to her, no step is told as if it were so now", async () => {
  const c = await page([{ id: "1", author: "person", text: "hello", answer: { state: "working", step: "looking" } }]);
  down = true;
  await c.reread();
  await c.settled(() => expect([stepOf(c.el), !!c.el.querySelector(".talkin > .note")]).toEqual([null, true]));
  down = false;
  await c.reread();
  await c.settled(() => expect(stepOf(c.el)).toEqual(twice("Looking it up")));
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  await act(async () => void dispatchEvent(new Event("offline")));
  expect(stepOf(c.el)).toBeNull();
});

test("a web address in either one's words is a link that opens beside the portal and is not told where from", async () => {
  const c = await page([{ id: "1", author: "nora", text: "It is https://example.org/form." }, { id: "2", author: "person", text: "or https://example.org/b" }]);
  const links = [...c.el.querySelectorAll<HTMLAnchorElement>(".bub a")];
  expect(links.map((a) => [a.textContent, a.href, a.target, a.rel])).toEqual(["https://example.org/form", "https://example.org/b"].map((to) => [to, to, "_blank", "noreferrer noopener"]));
  expect(c.line("It is").querySelector(".bub")!.textContent).toBe("It is https://example.org/form.");
});

test("a later read that fails is told where it is seen, beside the box, with how old the lines are", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday." }]);
  down = true;
  await c.reread();
  await c.settled(() => expect(c.el.querySelector(".talkin > .note")?.textContent).toMatch(/^The conversation can't be read right now\. What you see was read at \d\d:\d\d\./));
  expect([c.el.querySelector(".log .note"), !!c.line("Monday.")]).toEqual([null, true]);
});

test("each line says who said it, and only what she writes now is read out", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }, { id: "2", author: "person", text: "thanks" }];
  const c = await page(room);
  expect([...c.el.querySelectorAll(".m > .sr")].map((s) => s.textContent)).toEqual(["Nora:", "You:"]);
  const aloud = () => c.el.querySelector(".talkin > .sr")!.textContent;
  expect([c.el.querySelector(".log")!.getAttribute("aria-live"), aloud()]).toEqual(["off", ""]);
  room.push({ id: "3", author: "person", text: "and Tuesday?" });
  await c.reread();
  expect(aloud()).toBe("");
  room.push({ id: "4", author: "nora", text: "Nothing on Tuesday." });
  await c.reread();
  await c.settled(() => expect(aloud()).toBe("Nora: Nothing on Tuesday."));
});

test("what was said in a call says so and where it broke off, and is neither read out again nor new", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }];
  const c = await page(room);
  room.push({ id: "2", author: "person", text: "And Tuesday?", spoken: "settled" }, { id: "3", author: "nora", text: "Nothing on", spoken: "cut_off", camera: true });
  await c.reread();
  await c.settled(() => expect(c.line("Nothing on").querySelector(".from")!.textContent).toMatch(/, Said in a call, broken off, camera on$/));
  expect(c.line("And Tuesday?").querySelector(".from")!.textContent).toMatch(/, Said in a call$/);
  expect(c.line("Monday.").textContent).not.toMatch(/in a call/);
  expect([c.talk.wrote.get(), c.el.querySelector(".talkin > .sr")!.textContent]).toEqual([false, ""]);
});

test("that she wrote while nobody looked is marked until it is looked at, and kept on the device by the line's id alone", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], kept = () => localStorage.getItem("nora/a/seen");
  let c = await page(room);
  // What was there before this device first showed it is not new.
  await c.settled(() => expect([c.talk.wrote.get(), kept()]).toEqual([false, "1"]));
  room.push({ id: "2", author: "person", text: "thanks" });
  await c.reread();
  expect(c.talk.wrote.get()).toBe(false);
  room.push({ id: "3", author: "nora", text: "Nothing on Tuesday." });
  // The portal was closed meanwhile.
  await act(async () => root!.unmount());
  document.body.replaceChildren();
  c = await page(room);
  await c.settled(() => expect([c.talk.wrote.get(), kept()]).toEqual([true, "1"]));
  expect([c.el.querySelector(".toend")!.getAttribute("aria-label"), c.el.querySelector(".toend .wrote")!.getAttribute("aria-label")]).toEqual(["Go to what Nora wrote", "Nora has written"]);
  await act(async () => c.talk.open.set(true));
  await c.settled(() => expect([c.talk.wrote.get(), kept(), c.el.querySelector(".wrote")]).toEqual([false, "3", null]));
  expect(Object.values({ ...localStorage }).join()).not.toContain("Tuesday");
});

const SEEN = "nora/a/seen";
/** Another window of this person looked at a line. */
const lookedElsewhere = (id: string) => act(async () => { localStorage.setItem(SEEN, id); dispatchEvent(new StorageEvent("storage", { key: SEEN, newValue: id })); });
test("two windows that look at once do not write against each other, and an older line never takes the place of a newer", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room);
  await act(async () => c.talk.open.set(true));
  await c.settled(() => expect(localStorage.getItem(SEEN)).toBe("1"));
  // The other has read a reply that this one has not. Looking away and back changes nothing about that.
  await lookedElsewhere("2");
  await act(async () => c.talk.open.set(false));
  expect([localStorage.getItem(SEEN), c.talk.wrote.get()]).toEqual(["2", false]);
  await act(async () => c.talk.open.set(true));
  expect(localStorage.getItem(SEEN)).toBe("2");
  room.push({ id: "2", author: "nora", text: "At nine." }, { id: "3", author: "nora", text: "With the form." });
  await c.reread();
  await c.settled(() => expect(localStorage.getItem(SEEN)).toBe("3"));
});

test("the mark goes when her newest line was looked at in another window, and not for an older one", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room);
  room.push({ id: "2", author: "nora", text: "At nine." });
  await c.reread();
  await c.settled(() => expect(c.talk.wrote.get()).toBe(true));
  await lookedElsewhere("1");
  expect(c.talk.wrote.get()).toBe(true);
  await lookedElsewhere("2");
  expect(c.talk.wrote.get()).toBe(false);
  room.push({ id: "3", author: "nora", text: "With the form." });
  await c.reread();
  await c.settled(() => expect(c.talk.wrote.get()).toBe(true));
  // The other window has read further than this one has.
  await lookedElsewhere("4");
  expect(c.talk.wrote.get()).toBe(false);
});

test("in the open conversation her line is marked while its person has gone back in it, or looks at something else", async () => {
  const { focusManager } = await import("@tanstack/react-query");
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room), log = c.el.querySelector<HTMLElement>(".log")!;
  await act(async () => c.talk.open.set(true));
  let top = 900;
  Object.defineProperties(log, { scrollHeight: { get: () => 1000 }, clientHeight: { get: () => 100 }, scrollTop: { get: () => top } });
  const scroll = (to: number) => act(async () => { top = to; log.dispatchEvent(new Event("scroll")); });
  await scroll(900);
  await scroll(100);
  room.push({ id: "2", author: "nora", text: "At nine." });
  await c.reread();
  await c.settled(() => expect([c.talk.wrote.get(), localStorage.getItem(SEEN)]).toEqual([true, "1"]));
  await scroll(900);
  await c.settled(() => expect([c.talk.wrote.get(), localStorage.getItem(SEEN)]).toEqual([false, "2"]));
  await act(async () => focusManager.setFocused(false));
  room.push({ id: "3", author: "nora", text: "With the form." });
  await c.reread();
  await c.settled(() => expect([c.talk.wrote.get(), localStorage.getItem(SEEN)]).toEqual([true, "2"]));
  await act(async () => focusManager.setFocused(undefined));
  await c.settled(() => expect([c.talk.wrote.get(), localStorage.getItem(SEEN)]).toEqual([false, "3"]));
});

test("whoever sends from further back is taken to the end, and nobody is for a line of hers", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room), log = c.el.querySelector<HTMLElement>(".log")!, went = vi.fn();
  let top = 900;
  await act(async () => c.talk.open.set(true));
  Object.defineProperties(log, { scrollHeight: { get: () => 1000 }, clientHeight: { get: () => 100 }, scrollTop: { get: () => top }, scrollTo: { value: went } });
  for (top of [900, 100]) await act(async () => void log.dispatchEvent(new Event("scroll")));
  went.mockClear();
  room.push({ id: "2", author: "nora", text: "At nine." });
  await c.reread();
  await c.settled(() => expect(c.line("At nine.")).toBeDefined());
  expect(went).not.toHaveBeenCalled();
  await c.say("thanks");
  await act(async () => sends(c).click());
  await c.settled(() => expect(went).toHaveBeenCalled());
});

test("a device that keeps nothing still marks what she wrote while the page was open", async () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("refused"); });
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room);
  room.push({ id: "2", author: "nora", text: "At nine." });
  await c.reread();
  await c.settled(() => expect(c.talk.wrote.get()).toBe(true));
  await act(async () => c.talk.open.set(true));
  await c.settled(() => expect(c.talk.wrote.get()).toBe(false));
});

test("a device that is full does not call her line new again after it was looked at", async () => {
  const room: Item[] = [{ id: "1", author: "nora", text: "Monday." }], c = await page(room);
  await c.settled(() => expect(localStorage.getItem(SEEN)).toBe("1"));
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
  room.push({ id: "2", author: "nora", text: "At nine." });
  await c.reread();
  await c.settled(() => expect(c.talk.wrote.get()).toBe(true));
  await act(async () => c.talk.open.set(true));
  await c.settled(() => expect(c.talk.wrote.get()).toBe(false));
  await act(async () => c.talk.open.set(false));
  expect([c.talk.wrote.get(), localStorage.getItem(SEEN)]).toEqual([false, "1"]);
});

test("after a reload the words in the box still answer the words of hers that were picked, though her line is read later", async () => {
  localStorage.setItem("nora/a/draft", "make it ten");
  localStorage.setItem("nora/a/subject", JSON.stringify({ about: null, answers: { line: "1", part: [10, 14] } }));
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine, with the form." }]);
  await c.settled(() => expect([c.el.querySelector("textarea")!.value, c.el.querySelector(".ctx .cut")?.textContent]).toEqual(["make it ten", "nine"]));
  await act(async () => c.el.querySelector<HTMLButtonElement>(".comp .b.pri")!.click());
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "make it ten", reply_to: { message_id: "1", part: "nine" } }]));
  expect([localStorage.getItem("nora/a/draft"), localStorage.getItem("nora/a/subject"), c.el.querySelector(".ctx")]).toEqual([null, null, null]);
});

test("what is answered is kept as it is picked, and no longer once it is let go", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine." }]);
  await c.press(c.line("Monday"), "Reply to this");
  expect(localStorage.getItem("nora/a/subject")).toBe('{"about":null,"answers":{"line":"1","part":null}}');
  await c.press(c.el, "Stop replying to this");
  expect(localStorage.getItem("nora/a/subject")).toBeNull();
});

test("her first words in an empty room are marked too", async () => {
  const room: Item[] = [], c = await page(room);
  await c.settled(() => expect(localStorage.getItem("nora/a/seen")).toBe("none"));
  room.push({ id: "1", author: "nora", text: "The bell is mended." });
  await c.reread();
  await c.settled(() => expect(c.talk.wrote.get()).toBe(true));
});

test("Send leaves the cursor in the box", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday." }]);
  await act(async () => {
    const box = c.el.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(box, "x");
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
  expect(c.el.querySelector(".comp .b.pri")!.dispatchEvent(new Event("pointerdown", { bubbles: true, cancelable: true }))).toBe(false);
});

test("a line with only a file has nothing of hers to copy, and beside her words it is not one of them", async () => {
  const c = await page([{ id: "1", author: "nora", text: null, files: 1 }, { id: "2", author: "nora", text: "The form.", files: 2 }]);
  expect(c.buttons(c.el.querySelector<HTMLElement>(".m")!)).toEqual(["Open large: 0.png"]);
  expect([...c.line("The form.").querySelectorAll(".bub")].map((b) => b.textContent)).toEqual(["The form."]);
});

test.each([
  [[["messages", "unavailable"]], "She can't answer for now"],
  [[["model", "degraded"], ["messages", "ok"]], "Her answers may take longer for now"],
  [[["files", "unavailable"], ["model", "ok"], ["messages", "unknown"]], "Your conversation in the web app"],
] as [[string, string][], string][])("its head says so where she may not answer soon: %j", async (parts, says) => {
  ill = parts;
  const c = await page([{ id: "1", author: "nora", text: "Monday." }]);
  await c.settled(() => expect(c.el.querySelector(".chead [role=status]")!.textContent).toBe(says));
});

const about = (c: { el: HTMLElement }) => c.el.querySelector(".comp .picked .about")?.textContent;
const type = (el: HTMLElement, text: string) => act(async () => {
  const box = el.querySelector("textarea")!;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(box, text);
  box.setSelectionRange(text.length, text.length);
  box.dispatchEvent(new Event("input", { bubbles: true }));
});

test("a line says what it was asked about by the name that Nora gives, and by its kind where she gives none", async () => {
  more["files/documents"] = [{ id: "d", title: "Boiler repair", platform: "signal" }];
  const c = await page([{ id: "1", author: "person", text: "first", about: { kind: "thread", id: "t", name: "Dinner on Friday" } }, { id: "2", author: "person", text: "second", about: { kind: "document", id: "d", name: null } }]);
  expect(["first", "second"].map((w) => c.line(w).querySelector(".about")!.textContent)).toEqual(["About Dinner on Friday", "About a document"]);
  // Naming what a line was about asks for nothing.
  expect(asked.filter((p) => /documents|threads/.test(p))).toEqual([]);
});

test("typing @ finds only what she can be asked about, and reads the names only then", async () => {
  more = {
    "management/rooms": [{ id: "r", name: "Hikers", platform: "signal", unit: "u" }],
    "graph/threads": [{ id: "t", text: "Dinner on Friday", people: [] }, { id: "bare", text: null, people: [] }],
    "files/documents": [{ id: "d", title: "Kyoto in March", platform: "portal" }, { id: "other", title: "Boiler repair", platform: "signal" }],
  };
  const c = await page([{ id: "1", author: "nora", text: "hello" }]);
  expect(asked.filter((p) => /documents|threads/.test(p))).toEqual([]);
  await type(c.el, "why @");
  const names = () => [...c.el.querySelectorAll(".points .jn")].map((n) => n.textContent);
  // Looked at outside of `act`, which forgets what is still to be drawn when something in it fails.
  await vi.waitFor(async () => { await act(async () => { await new Promise((go) => setTimeout(go, 20)); }); expect(names()).toEqual(["Dinner on Friday", "Kyoto in March"]); });
  await act(async () => c.el.querySelector<HTMLElement>(".points button")!.click());
  expect([about(c), c.el.querySelector("textarea")!.value.trim()]).toEqual(["About Dinner on Friday", "why"]);
  expect(location.href + JSON.stringify(history.state)).not.toContain("Dinner");
  expect(JSON.stringify({ ...localStorage })).not.toContain("Dinner");
  await c.say("why?");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "why?", about: { kind: "thread", id: "t" } }]));
  expect(about(c)).toBeUndefined();
  await c.say("and then?");
  await c.settled(() => expect(c.posts).toHaveLength(2));
  expect(c.posts[1]).not.toHaveProperty("about");
});

test("after a reload the words being typed are about the same again, by the name it has now", async () => {
  more["graph/threads/t"] = { id: "t", text: "Dinner on Saturday", people: [] };
  localStorage.setItem("nora/a/draft", "move it");
  localStorage.setItem("nora/a/subject", JSON.stringify({ about: { kind: "thread", id: "t", label: "" }, answers: null }));
  const c = await page([]);
  await c.settled(() => expect(about(c)).toBe("About Dinner on Saturday"));
  await act(async () => c.talk.about.set({ kind: "document", id: "gone", label: "" }));
  await c.settled(() => expect([asked.includes("files/documents/gone"), about(c)]).toEqual([true, "About a document"]));
});

test("a message can answer a line of hers and be about something at once, and one she would not take keeps both what it says and what it is about", async () => {
  const c = await page([{ id: "1", author: "nora", text: "Monday at nine." }], (_, nth) => (nth === 1 ? "rejected" : "complete"));
  await act(async () => c.talk.about.set({ kind: "row", id: "tea", label: "Likes tea" }));
  await c.press(c.line("Monday"), "Reply to this");
  await c.say("is it?");
  const both = { text: "is it?", about: { kind: "row", id: "tea" }, reply_to: { message_id: "1", part: null } };
  await c.settled(() => expect(c.posts).toMatchObject([both]));
  await c.settled(() => expect(c.line("is it?").textContent).toContain("Nora would not take this."));
  expect(c.line("is it?").querySelector(".about")!.textContent).toBe("About Likes tea");
  await c.press(c.line("is it?"), "Send it without the reply");
  await c.settled(() => expect(c.posts[1]).toMatchObject({ ...both, reply_to: null }));
});

test("opening the conversation about nothing leaves what is being typed, and what it is about, as it is", async () => {
  const c = await page([]), { askAbout } = await import("./state");
  await act(async () => askAbout({ kind: "thread", id: "t", label: "Dinner" }));
  await type(c.el, "make it");
  await act(async () => askAbout(null));
  expect(about(c)).toBe("About Dinner");
  await type(c.el, "");
  await act(async () => askAbout(null));
  expect(about(c)).toBeUndefined();
});

const HIKERS = [{ id: "r", name: "Hikers", platform: "signal", unit: "u" }], DINNER = [{ id: "t", text: "Dinner on Friday", people: [] }];
const list = (c: { el: HTMLElement }) => c.el.querySelector(".points");
/** Outside of `act`, which forgets what is still to be drawn when something in it fails. */
const comes = (is: () => void) => vi.waitFor(async () => { await act(async () => { await new Promise((go) => setTimeout(go, 20)); }); is(); });
/** Whether the key was left to the box. */
const key = async (el: HTMLElement, name: string) => { let left = false; await act(async () => { left = el.querySelector("textarea")!.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true })); }); return left; };

test.each([["nothing by that name", []], ["names that are still to come", "never"], ["names that cannot be read", "ill"]] as const)("with %s, the list closes and the key does what it does without it", async (_, documents) => {
  more = { "management/rooms": HIKERS, "graph/threads": DINNER, "files/documents": documents };
  const c = await page([]);
  await type(c.el, "write to @nobody");
  await comes(() => expect(list(c)).not.toBeNull());
  expect([await key(c.el, "Tab"), list(c)]).toEqual([true, null]);
  await type(c.el, "write to @nobody2");
  await comes(() => expect(list(c)).not.toBeNull());
  await key(c.el, "Enter");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "write to @nobody2" }]));
});

test("where the list has something, Enter chooses it and sends nothing", async () => {
  more = { "management/rooms": HIKERS, "graph/threads": DINNER, "files/documents": [] };
  const c = await page([]);
  await type(c.el, "why @din");
  await comes(() => expect(list(c)?.textContent).toContain("Dinner on Friday"));
  await key(c.el, "Enter");
  expect([about(c), c.posts]).toEqual(["About Dinner on Friday", []]);
});

test.each([["more is still to come", "never", "Still loading"], ["some could not be read", "ill", "Some of the names"]] as const)("below what was found the list says that %s", async (_, documents, says) => {
  more = { "management/rooms": HIKERS, "graph/threads": DINNER, "files/documents": documents };
  const c = await page([]);
  await type(c.el, "why @din");
  await comes(() => expect([...c.el.querySelectorAll(".points .jn")].map((n) => n.textContent)).toEqual(["Dinner on Friday"]));
  await comes(() => expect(list(c)!.lastElementChild!.textContent).toContain(says));
});

test("what asks again for the names is reached by the arrow keys past the last of them, and the box goes on as it was", async () => {
  more = { "management/rooms": HIKERS, "graph/threads": [...DINNER, { id: "t2", text: "Dinner on Monday", people: [] }], "files/documents": "ill" };
  const c = await page([]), box = c.el.querySelector("textarea")!, again = () => list(c)!.querySelector<HTMLElement>(".note button")!, on = () => list(c)!.querySelector("[data-highlighted] .jn")?.textContent;
  await act(async () => box.focus());
  await type(c.el, "why @din");
  await comes(() => expect([list(c)?.querySelectorAll(".jn").length, !!again()]).toEqual([2, true]));
  await key(c.el, "ArrowDown");
  expect([on(), document.activeElement]).toEqual(["Dinner on Monday", box]);
  await key(c.el, "ArrowDown");
  expect(document.activeElement).toBe(again());
  await act(async () => void again().dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true })));
  expect([document.activeElement, !!list(c)]).toEqual([box, true]);
  // With no name found it is the only one there is to go to.
  await type(c.el, "why @boil");
  await comes(() => expect(list(c)?.querySelectorAll(".jn")).toHaveLength(0));
  await key(c.el, "ArrowUp");
  expect(document.activeElement).toBe(again());
  more["files/documents"] = [{ id: "d", title: "Boiler repair", platform: "portal" }];
  await act(async () => again().click());
  expect(document.activeElement).toBe(box);
  await comes(() => expect([on(), box.value]).toEqual(["Boiler repair", "why @boil"]));
});

const TAKES = { "system/installations": [{ id: "installation", timezone: "Asia/Hong_Kong", map_seconds: null, notification_key: null, uploads: { size: 20, count: 3, media_types: null, voice_seconds: null } }] };
type Page = Awaited<ReturnType<typeof page>>;
const file = (name: string, holds = name) => new File([holds], name, { type: "text/plain" });
/** Chooses files the way a browser hands them over. */
async function choose(c: Page, ...files: File[]) {
  await c.settled(() => expect(c.el.querySelector("input[type=file]")).not.toBeNull());
  const box = c.el.querySelector<HTMLInputElement>("input[type=file]")!;
  Object.defineProperty(box, "files", { configurable: true, value: files });
  await act(async () => void box.dispatchEvent(new Event("change", { bubbles: true })));
}
const chosen = (c: Page) => [...c.el.querySelectorAll(".chosen li")].map((li) => [li.querySelector("b")!.textContent, li.querySelector("[role=alert]")?.textContent ?? null]);
const sends = (c: Page) => c.el.querySelector<HTMLButtonElement>(".comp .b.pri")!;

test("files go to Nora when they are chosen, and with the message in that order, with words or without", async () => {
  more = TAKES;
  const c = await page([]);
  await choose(c, file("b.txt"), file("a.txt"));
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  expect(puts.map((p) => p.bytes)).toEqual(["b.txt", "a.txt"]);
  const hash = Buffer.from(await crypto.subtle.digest("SHA-256", new TextEncoder().encode("b.txt"))).toString("base64");
  expect(puts[0]!.digest).toBe(`sha-256=:${hash}:`);
  await c.say("these two");
  await c.settled(() => expect(c.posts).toHaveLength(1));
  expect(c.posts[0]).toMatchObject({ text: "these two", attachments: [{ key: puts[0]!.key, name: "b.txt", voice: false }, { key: puts[1]!.key, name: "a.txt", voice: false }] });
  expect(chosen(c)).toEqual([]);
  await choose(c, file("c.txt"));
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  await act(async () => sends(c).click());
  await c.settled(() => expect(c.posts[1]).toMatchObject({ text: "", attachments: [{ name: "c.txt" }] }));
});

test("a file that cannot go says which and why, nothing goes meanwhile, and the words stay", async () => {
  more = TAKES;
  holds = (nth) => (nth === 1 ? [400, { error: "digest_mismatch" }] : [200, {}]);
  const c = await page([]);
  await choose(c, file("good.txt"), file("big.txt", "x".repeat(21)), file("none.txt", ""), file("fourth.txt"));
  await c.settled(() => expect(chosen(c)).toEqual([["good.txt", "It was damaged on its way."], ["big.txt", expect.stringContaining("Too large. Nora takes files up to")], ["none.txt", "There is nothing in this file."]]));
  expect(c.el.querySelector(".chosen > [role=alert]")!.textContent).toBe("Not added: fourth.txt");
  await c.say("look");
  expect([c.posts.length, c.el.querySelector("textarea")!.value, sends(c).disabled]).toEqual([0, "look", true]);
  await c.press(c.el, "Take big.txt off");
  await c.press(c.el, "Take none.txt off");
  await c.press(c.el, "Send good.txt once more");
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  // The same file under the same key, whatever became of the first try.
  expect(new Set(puts.map((p) => p.key)).size).toBe(1);
  await act(async () => sends(c).click());
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "look", attachments: [{ name: "good.txt" }] }]));
});

test("a message with files that she would not take goes back to the box, words and files, and the files go to her anew", async () => {
  more = TAKES;
  const c = await page([], (_, nth) => (nth === 1 ? "rejected" : "complete"));
  await choose(c, file("a.txt"));
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  await act(async () => c.talk.about.set({ kind: "thread", id: "t1", label: "Dinner" }));
  await c.say("look");
  await c.settled(() => expect(c.line("look").textContent).toContain("Its files may have waited too long"));
  expect(c.buttons(c.line("look"))).toEqual(["Put it back to edit", "Remove it"]);
  await c.press(c.line("look"), "Put it back to edit");
  await c.settled(() => expect([c.el.querySelector("textarea")!.value, chosen(c), sends(c).disabled, puts.length]).toEqual(["look", [["a.txt", null]], false, 2]));
  expect(puts[0]!.key).not.toBe(puts[1]!.key);
  await act(async () => sends(c).click());
  await c.settled(() => expect(c.posts[1]).toMatchObject({ text: "look", about: { kind: "thread", id: "t1" }, attachments: [{ key: puts[1]!.key }] }));
});

test("which files a message had no room for is told to nobody who comes after", async () => {
  more = TAKES;
  const c = await page([]);
  await choose(c, file("1.txt"), file("2.txt"), file("3.txt"), file("private.txt"));
  await c.settled(() => expect(c.el.textContent).toContain("Not added: private.txt"));
  await act(async () => (await import("./unsent")).writtenBy("b"));
  expect(c.el.textContent).not.toContain(".txt");
});

test("where this Nora takes no files there is no way to add one, and nothing to record with", async () => {
  vi.stubGlobal("MediaRecorder", class {});
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn() } });
  more = { "system/installations": [{ ...TAKES["system/installations"][0], uploads: null }] };
  const c = await page([]);
  await c.settled(() => expect(asked).toContain("system/installations"));
  expect(c.buttons(c.el.querySelector<HTMLElement>(".say")!)).toEqual(["What it is about", "Send"]);
  more = TAKES;
  await act(async () => root!.unmount());
  const other = await page([]);
  await other.settled(() => expect(other.buttons(other.el.querySelector<HTMLElement>(".say")!)).toEqual(["What it is about", "Add files", "Record a voice note", "Send"]));
});

test("the files of a line stand in the order they were sent: pictures to enlarge, sounds to play, and the rest only to keep", async () => {
  const c = await page([{ id: "1", author: "person", text: null, files: [attached("file", "application/pdf", "plan.pdf"), attached("image"), attached("image", "image/png", "b.png"), attached("voice", "audio/webm", null)] }]);
  const line = c.el.querySelector<HTMLElement>(".m .linefiles")!;
  expect([...line.children].map((e) => e.className)).toEqual(["filed", "bk-pictures", "heard"]);
  expect(line.querySelector("a")!.getAttribute("href")).toBe("/v1/files/blobs/k-plan.pdf");
  expect(line.querySelector("a")!.getAttribute("download")).toBe("plan.pdf");
  expect(c.buttons(line)).toEqual(["Open large: a.png", "Open large: b.png", "Play"]);
  expect(line.querySelector("[role=group]")!.getAttribute("aria-label")).toBe("Voice note");
});

/** A microphone, and what a browser records with it. */
function microphone(allow = true) {
  const track = { stop: vi.fn() }, ask = vi.fn(async () => { if (!allow) throw new DOMException("no", "NotAllowedError"); return { getTracks: () => [track] }; });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: ask } });
  const held: (() => void)[] = [];
  vi.stubGlobal("MediaRecorder", class {
    state = "inactive"; mimeType = "audio/webm;codecs=opus"; ondataavailable = (_: { data: Blob }) => {}; onstop = () => {};
    start() { if (more.broken) throw new DOMException("no", "NotSupportedError"); this.state = "recording"; }
    stop() { this.state = "inactive"; const end = () => { this.ondataavailable({ data: new Blob(["said"]) }); this.onstop(); }; if (more.slow) held.push(end); else end(); }
  });
  return { ask, track, /** What a browser that takes its time hands over at last. */ hand: () => act(async () => held.splice(0).forEach((end) => end())) };
}
test("the microphone is asked for on a press alone, let go of at the end, and the note waits beside the words", async () => {
  more = TAKES;
  const { ask, track } = microphone(), c = await page([]);
  (await import("./state")).talk.open.set(true);
  await c.settled(() => expect(c.buttons(c.el)).toContain("Record a voice note"));
  expect(ask).not.toHaveBeenCalled();
  await c.press(c.el, "Record a voice note");
  expect(c.el.querySelector(".speaking")!.textContent).toMatch(/Recording, 0:\d\d/);
  // What is being said would not go with the words.
  await c.say("listen");
  expect([c.posts, sends(c).disabled]).toEqual([[], true]);
  await c.press(c.el, "Throw the voice note away");
  expect([track.stop.mock.calls.length, chosen(c)]).toEqual([1, []]);
  await c.press(c.el, "Record a voice note");
  await c.press(c.el, "Finish the voice note");
  expect(track.stop).toHaveBeenCalledTimes(2);
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  await act(async () => sends(c).click());
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "listen", attachments: [{ key: puts[0]!.key, name: null, voice: true }] }]));
});

test("a browser that keeps the microphone to itself is told of, and closing the conversation ends a recording but loses nothing", async () => {
  more = TAKES;
  microphone(false);
  const c = await page([]), { talk } = await import("./state");
  talk.open.set(true);
  await c.settled(() => expect(c.buttons(c.el)).toContain("Record a voice note"));
  await c.press(c.el, "Record a voice note");
  expect(c.el.querySelector(".speaking [role=alert]")!.textContent).toContain("does not let the web app use the microphone");
  const { track } = microphone();
  await c.press(c.el, "Record a voice note");
  await act(async () => talk.open.set(false));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(chosen(c).map(([name]) => name)).toEqual(["Voice note"]);
});

test("what is being said by somebody who leaves is given to nobody, and the microphone stops", async () => {
  more = TAKES;
  const { ask, track, hand } = microphone(), c = await page([]), { writtenBy } = await import("./unsent"), { talk } = await import("./state");
  const record = async () => { await act(async () => { writtenBy("a"); talk.open.set(true); }); await c.settled(() => expect(c.buttons(c.el)).toContain("Record a voice note")); await c.press(c.el, "Record a voice note"); };
  const left = () => [chosen(c), Object.keys(localStorage).filter((key) => key.includes("/file/")), !!c.el.querySelector(".speaking")];
  await record();
  await act(async () => writtenBy("b"));
  expect([track.stop.mock.calls.length, left()]).toEqual([1, [[], [], false]]);
  // Finished before they left, and handed over by the browser only after.
  more = { ...TAKES, slow: {} };
  await record();
  await c.press(c.el, "Finish the voice note");
  await act(async () => writtenBy("b"));
  await hand();
  expect([track.stop.mock.calls.length, left()]).toEqual([2, [[], [], false]]);
  // They left while the browser still asked.
  let allow = () => {};
  ask.mockImplementationOnce(() => new Promise((go) => { allow = () => go({ getTracks: () => [track] }); }));
  await record();
  await act(async () => writtenBy("b"));
  await act(async () => allow());
  expect([track.stop.mock.calls.length, left()]).toEqual([3, [[], [], false]]);
});

test("a note that is being recorded has its place among the files, a full tray offers none, and one that is finished is kept whatever came meanwhile", async () => {
  more = TAKES;
  microphone();
  const c = await page([]), { choose: put } = await import("./unsent");
  (await import("./state")).talk.open.set(true);
  await choose(c, file("1.txt"));
  await c.press(c.el, "Record a voice note");
  await choose(c, file("2.txt"), file("3.txt"));
  expect([chosen(c).map(([name]) => name), c.el.querySelector(".chosen > [role=alert]")!.textContent]).toEqual([["1.txt", "2.txt"], "Not added: 3.txt"]);
  // Another page of theirs knows nothing of the recording.
  await act(async () => put([{ key: "elsewhere", name: "4.txt", type: "", size: 1, voice: false }]));
  await c.press(c.el, "Finish the voice note");
  expect(chosen(c).map(([name]) => name)).toEqual(["1.txt", "2.txt", "4.txt", "Voice note"]);
  expect(c.el.querySelector(".chosen")!.textContent).toContain("A message holds 3 files. Take off what is over.");
  expect(c.buttons(c.el)).not.toContain("Record a voice note");
  await c.press(c.el, "Take 4.txt off");
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  expect([c.el.querySelector(".chosen > p"), c.buttons(c.el).includes("Record a voice note")]).toEqual([null, false]);
});

test("a recording that cannot begin leaves no microphone on", async () => {
  more = { ...TAKES, broken: {} };
  const { track } = microphone(), c = await page([]);
  (await import("./state")).talk.open.set(true);
  await c.settled(() => expect(c.buttons(c.el)).toContain("Record a voice note"));
  await c.press(c.el, "Record a voice note");
  expect([track.stop.mock.calls.length, c.el.querySelector(".speaking [role=alert]")!.textContent]).toEqual([1, "The microphone could not be used. Another app may have it."]);
});

test("the address that a voice note is played from is a sound's, whatever its bytes were called, and is given back", async () => {
  const made: Blob[] = [], freed: string[] = [];
  [URL.createObjectURL, URL.revokeObjectURL] = [(it) => `blob:${made.push(it as Blob)}`, (url) => void freed.push(url)];
  more = TAKES;
  await page([]);
  const { bringFiles, soundOf } = await import("./files"), { takeOff, unsent } = await import("./unsent");
  for (const type of ["audio/mp4", "text/html"]) await act(async () => bringFiles([new File(["<b>said</b>"], "", { type })], { size: 1_000, count: 10, media_types: null, voice_seconds: null }, true));
  const keys = unsent.get().files.map((f) => f.key);
  expect([...keys, ...keys].map(soundOf)).toEqual(["blob:1", "blob:2", "blob:1", "blob:2"]);
  expect(made.map((b) => [b.type, b.size])).toEqual([["audio/mp4", 11], ["audio/webm", 11]]);
  await act(async () => takeOff(...keys));
  expect(freed).toEqual(["blob:1", "blob:2"]);
});

test("a name goes to Nora without the marks she refuses, and with a plain one where nothing is left", async () => {
  more = TAKES;
  const c = await page([]);
  await choose(c, file("\u200e plan\u202e\u2066.pdf\n"), file("\u200f\u200e"));
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  await act(async () => sends(c).click());
  await c.settled(() => expect(c.posts[0]!.attachments!.map((a) => a.name)).toEqual(["plan.pdf", "File"]));
  const { named } = await import("./files");
  // Every one that Nora refuses (nora/conversation/adapters/portal_message.py), and none that belongs to a word or a picture.
  const refused = [[0, 0x1f], [0x7f, 0x9f], [0x61c, 0x61c], [0x200e, 0x200f], [0x2028, 0x202e], [0x2066, 0x2069], [0xd800, 0xdfff]].flatMap(([from, to]) => Array.from({ length: to! - from! + 1 }, (_, n) => from! + n));
  expect(refused.filter((code) => named(`a${String.fromCharCode(code)}b`) !== "ab")).toEqual([]);
  expect(["👩‍🚀 行山.png", "می‌خواهم.txt", "e\u0301.md"].map(named)).toEqual(["👩‍🚀 行山.png", "می‌خواهم.txt", "e\u0301.md"]);
  expect([...named(`${"長".repeat(300)}.pdf`)]).toHaveLength(255);
});

/** Follows the tries of one file on a clock of its own. A try is over only once the next wait has begun: until then the file is read and hashed, or her answer is, and to move the clock on would do nothing. */
function tries() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const { setTimeout: clock } = globalThis, waits: number[] = [], end = () => { if (vi.isFakeTimers()) { globalThis.setTimeout = clock; vi.useRealTimers(); } };
  onTestFinished(end);
  globalThis.setTimeout = ((go: () => void, ms: number) => { if ([5_000, 10_000, 20_000, 40_000].includes(ms)) waits.push(ms); return clock(go, ms); }) as never;
  const until = (is: () => boolean) => act(async () => { while (!is()) await new Promise((go) => setImmediate(go)); });
  return {
    pass: (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms))),
    /** So many tries went out, and she is left alone for so long after each. */
    over: async (...of: number[]) => { await until(() => waits.length >= of.length); expect([puts.length, waits]).toEqual([of.length, of]); },
    sent: (count: number) => until(() => puts.length >= count),
    end,
  };
}

test("while Nora is away the whole file is not sent to her every few seconds", async () => {
  more = TAKES;
  holds = (nth) => (nth < 5 ? [503, { outcome: "unavailable", payload: null }] : [200, {}]);
  const c = await page([]), waits: number[] = [];
  await c.settled(() => expect(c.el.querySelector("input[type=file]")).not.toBeNull());
  const { pass, over, sent, end } = tries();
  await choose(c, file("a.txt"));
  for (const wait of [5_000, 10_000, 20_000, 40_000]) {
    waits.push(wait);
    await over(...waits);
    await pass(wait - 1);
    await over(...waits);
    await pass(1);
  }
  await sent(5);
  end();
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  expect(puts).toHaveLength(5);
});

test("a file that waits is tried at once when they or Nora are back, and on a press, and then soon again", async () => {
  more = TAKES;
  holds = (nth) => (nth < 6 ? [503, { outcome: "unavailable", payload: null }] : [200, {}]);
  const c = await page([]), { session } = await import("../shell/session"), { live } = await import("../api/changes");
  await c.settled(() => expect(c.el.querySelector("input[type=file]")).not.toBeNull());
  const { pass, over, sent, end } = tries();
  await choose(c, file("a.txt"));
  await over(5_000);
  await pass(5_000);
  await over(5_000, 10_000);
  await act(async () => { session.set({ ...session.get(), sure: false }); session.set({ ...session.get(), sure: true }); });
  await over(5_000, 10_000, 5_000);
  await pass(5_000);
  await over(5_000, 10_000, 5_000, 10_000);
  await act(async () => live.set(true));
  await over(5_000, 10_000, 5_000, 10_000, 5_000);
  expect(sends(c).disabled).toBe(true);
  await c.press(c.el, "Send a.txt once more");
  await sent(6);
  end();
  await c.settled(() => expect([sends(c).disabled, c.buttons(c.el).includes("Send a.txt once more")]).toEqual([false, false]));
  expect(puts).toHaveLength(6);
});

test("Nora who is back while the answer that she is away is still being read is asked at once, without another wait", async () => {
  more = TAKES;
  let back = () => {};
  // Notices come again when her answer is there and its words are not read yet.
  holds = (nth) => { if (nth === 1) { back(); return [503, { outcome: "unavailable", payload: null }]; } return [200, {}]; };
  const c = await page([]), { live } = await import("../api/changes");
  await c.settled(() => expect(c.el.querySelector("input[type=file]")).not.toBeNull());
  back = () => live.set(true);
  const { sent, end } = tries();
  await choose(c, file("a.txt"));
  await sent(2);
  end();
  await c.settled(() => expect(sends(c).disabled).toBe(false));
  expect(puts).toHaveLength(2);
});
