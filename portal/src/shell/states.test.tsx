import { QueryClientProvider, useQuery, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { SignedOut, Unavailable, Unserved } from "../api/client";
import { ANSWERS, demo } from "../api/demo";
import { q } from "../api/queries";
import { people, rooms } from "../api/sample/common";
import { routes } from "../api/sample/fetch";
import { documents } from "../api/sample/merged";
import { CityMap } from "../circle/CityMap";
import { NowMap } from "../circle/Now";
import { pickPlace, showEveryone } from "../circle/moment";
import { Panel } from "../circle/Panel";
import Conversation from "../conversation/Conversation";
import DocumentPage from "../documents/DocumentPage";
import DocumentsPage from "../documents/DocumentsPage";
import { ManagePage } from "../manage/ManagePage";
import MusicPage from "../music/MusicPage";
import { NoraPage } from "../nora/NoraPage";
import { PersonPage } from "../people/PersonPage";
import { RoomPage } from "../rooms/RoomPage";
import { t } from "../i18n";
import PicturesPage from "../pictures/PicturesPage";
import { ReadNotice } from "../threads/ReadNotice";
import StatusPage from "../status/StatusPage";
import { ThreadPage } from "../threads/ThreadPage";
import { ThreadsPage } from "../threads/ThreadsPage";
import { YouPage } from "../you/YouPage";
import { NoraStatus } from "./Frame";
import { Jump, jump } from "./Jump";
import { askAgain, doubt, present, useManages } from "./session";
import { Waiting } from "./states";
import { onceDone, waitEnds } from "../testWait";

let box: HTMLElement, root: Root, client: QueryClient;
const offered = async () => { const [, path, answer] = routes.find(([, path]) => path.test("/v1/system/installations"))!; return (await answer(path.exec("/v1/system/installations")!, new Request(location.origin), new URL(location.origin))).json(); };
async function show(what: () => ReactNode) {
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: what });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  client = newCache();
  // The frame has read what the installation offers before a page of it is drawn.
  client.setQueryData(q.installation.queryKey, await offered() as never);
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const count = (what: string) => box.querySelectorAll(what).length;
const type = (field: HTMLInputElement, words: string) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new Event("input", { bubbles: true })); });
const again = () => box.querySelector<HTMLButtonElement>(".note.bad button");

beforeEach(() => {
  // Nor does the device know from the test before which groups they are in.
  localStorage.clear();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  // Somebody comes near every small sheet of a document, which is read only then, and near nothing else.
  vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe(el: Element) { if (el.matches(".leaf .paper")) this.tell([{ isIntersecting: true }]); } unobserve() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close() {} });
  askAgain();
  present({ person: people.you, operator: true });
  document.body.append((box = document.createElement("div")));
});
/** What a test put before the sample's own answers, taken away after it. */
const put: Parameters<typeof routes.unshift>[0][] = [];
/** Answers one of the sample's reads in a way of its own. */
function instead(path: RegExp, answer: () => Response | Promise<Response>) {
  const own: (typeof put)[number] = ["GET", path, answer];
  put.push(own);
  routes.unshift(own);
}
/** Answers a read only once it is told to, as one that is late while the others are there. */
function held(path: RegExp, items: object[]) {
  let come = () => {};
  const waits = new Promise<void>((go) => { come = go; });
  instead(path, async () => { await waits; return new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items, complete: true, next_cursor: null, order: "" } })); });
  return come;
}
const unserved = () => new Response(JSON.stringify({ error: "not_found" }), { status: 404 });
const cannot = () => new Response(JSON.stringify({ outcome: "unavailable", when: new Date().toISOString(), payload: null }), { status: 503 });
/** A read tells the page of its answer a tick after it has it. */
const tick = () => act(async () => void (await new Promise((told) => setTimeout(told))));
/** It gives up before the test does, or a wait that fails runs on into the tests after it. */
const settles = (is: () => void) => vi.waitFor(async () => { await tick(); is(); });

afterEach(async () => {
  for (const own of put.splice(0)) routes.splice(routes.indexOf(own), 1);
  await act(async () => { root.unmount(); demo.answers.set("now"); jump.set(false); });
  vi.useRealTimers();
  document.body.replaceChildren();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

const YOURS = ["Your accounts", "Your devices", "Your passkeys", "Your apps"];
/** Apps may only be off here, which Nora does not tell apart, so they are not said to be unreadable. */
const UNREAD = YOURS.filter((what) => what !== "Your apps");
const HERS = ["What she can do", "What she learned here", "What she came with"], SHEETS = documents().payload!.items.map((d) => d.title), PAST = Array<string>(14).fill("What happened before");
/** The frame knows whether somebody looks after anything before the page asks. */
const Beside = ({ children }: { children: ReactNode }) => (useManages(), children);
type Say = { late: string[][]; nothing: string[]; unread: string[] };
/** Of each page: what stands for it while it is read, when there is nothing and when it cannot be read; then the same of the parts that come after what `main` reads. */
const PAGES: { page: string; draw: () => ReactNode; whole: Say; main?: RegExp; parts?: Say }[] = [
  {
    page: "threads", draw: () => <ThreadsPage />, main: /^(rooms|threads|draft)/,
    // Where a thread takes place is read beside it, and has the shape of a small map while it comes later.
    whole: { late: [["Threads"]], nothing: ["What is still open, Nora keeps here."], unread: ["Words waiting for your yes", "Threads"] },
    parts: { late: [Array<string>(4).fill("The map")], nothing: [], unread: [] },
  },
  {
    page: "thread", draw: () => <ThreadPage id="thread-dinner" />,
    whole: { late: [["This thread"]], nothing: ["This thread is not there for you. It may have been revised from something you can't see."], unread: ["This thread"] },
  },
  {
    page: "the map's words", draw: () => <Panel />,
    whole: { late: [["The map"], ["Pictures"]], nothing: [`${t("circle.nothing")}${t("circle.nothingPlanned")}`], unread: ["The map", "Pictures"] },
  },
  {
    page: "person", draw: () => <PersonPage id={people.ravi.id} />, main: /^people/,
    whole: { late: [["People"], ["Pictures"]], nothing: ["This person is not there for you."], unread: ["People"] },
    // What is coming stands above their threads, so it has its shape there first.
    parts: { late: [["Where people are", "Events", "The map"]], nothing: [], unread: ["The map", "Threads", "Pictures", "Your rooms"] },
  },
  {
    page: "pictures", draw: () => <PicturesPage search={{}} />,
    whole: { late: [["Pictures"]], nothing: ["Pictures from posts and chats hang here."], unread: ["Pictures"] },
  },
  {
    page: "one picture", draw: () => <PicturesPage search={{ open: "photo-1-0" }} />, main: /^(rooms|pictures,unit)/,
    whole: { late: [["Pictures", "This picture"]], nothing: ["Pictures from posts and chats hang here.", "This picture is not there for you. It may have been taken down where it was posted."], unread: ["Pictures", "This picture"] },
    parts: { late: [["This picture"]], nothing: ["This picture is not there for you. It may have been taken down where it was posted."], unread: ["This picture"] },
  },
  {
    page: "room", draw: () => <RoomPage id={rooms.hikers.id} />, main: /^rooms,/,
    // The list of rooms, which is there sooner, has its name.
    whole: { late: [["Threads", "Documents", "Files", "The map", "People"], ["Files"], ["Files"]], nothing: ["This room is not there for you."], unread: ["This room"] },
    parts: { late: [["Threads", "Documents", "Files", "The map", "People"], ["Files"], ["Files"]], nothing: ["Only people in this room see who is in it."], unread: ["Threads", "The map", "Documents", "Files", "People"] },
  },
  {
    page: "music", draw: () => <MusicPage />, main: /^(rooms|music,)/,
    whole: { late: [["The music"], ["Played"]], nothing: [], unread: ["The music"] },
    parts: { late: [["Played"]], nothing: [], unread: ["Played"] },
  },
  {
    page: "documents", draw: () => <DocumentsPage tab="documents" />, main: /^documents($|,search)/,
    whole: { late: [["Documents"], SHEETS], nothing: ["Ask Nora to write it up, and it stays here."], unread: ["Documents"] },
    parts: { late: [SHEETS], nothing: [], unread: [] },
  },
  // The sample holds pages with little on them, which are asked for one after another.
  {
    page: "the files of a room", draw: () => <DocumentsPage tab="files" room={rooms.hikers.id} />, main: /^rooms/,
    whole: { late: [["Files"], ["Files"], ["Files"], ["Files"]], nothing: ["This room is not there for you."], unread: ["This room"] },
    parts: { late: [["Files"], ["Files"], ["Files"]], nothing: [], unread: ["Files"] },
  },
  { page: "files", draw: () => <DocumentsPage tab="files" />, whole: { late: [["Files"]], nothing: ["What Nora makes as a file comes here."], unread: ["Files"] } },
  {
    page: "document", draw: () => <DocumentPage id="doc-hill" />, main: /^documents,doc-hill$/,
    whole: { late: [["This document"]], nothing: ["This document is not there for you."], unread: ["This document"] },
    parts: { late: [["Versions"]], nothing: [], unread: ["Versions"] },
  },
  {
    page: "you, what she believes", draw: () => <YouPage view="beliefs" show={() => {}} />,
    whole: { late: [["What Nora believes about you"]], nothing: ["Nora gets to know you as you talk."], unread: ["What Nora believes about you"] },
  },
  {
    page: "you, what is yours to control", draw: () => <YouPage view="control" show={() => {}} />,
    whole: { late: [YOURS], nothing: ["Nora knows you in no chat yet. Your first account there can be added here by whoever looks after something of hers, and somebody who does can give you that.", "There is nothing here yet.", "Nothing set up yet.", "None."], unread: ["Your open requests to link accounts", ...UNREAD.toSpliced(2, 0, "Which devices are told")] },
  },
  {
    page: "manage", draw: () => <ManagePage view="people" />, main: /^managed,places/,
    whole: { late: [["What you manage"], ["What you manage"]], nothing: ["You look after nothing here."], unread: ["What you manage"] },
    // That nobody is there is also said to whoever lost it all, so what is theirs is asked for again.
    parts: { late: [["What you manage"]], nothing: ["You look after nothing here."], unread: ["Who looks after it", "What you manage", "People"] },
  },
  {
    page: "status", draw: () => <Beside><StatusPage /></Beside>, main: /^(health,parts|managed,)/,
    whole: { late: [["Nora's health"], PAST], nothing: ["Nora has recorded nothing about her parts yet."], unread: ["Nora's health"] },
    parts: { late: [PAST], nothing: [], unread: PAST },
  },
  { page: "nora", draw: () => <NoraPage />, whole: { late: [["Nora's state", ...HERS]], nothing: ["What she can do can't be read here.", "There is no skill of her own to show you here yet. She learns one by doing the same thing more than once."], unread: HERS } },
  // The frame says only what helps on every page.
  { page: "who is where, beside a page", draw: () => <NowMap />, whole: { late: [["Where people are"]], nothing: [], unread: ["Where people are"] } },
  { page: "Nora beside a page", draw: () => <NoraStatus />, whole: { late: [["Nora's state"]], nothing: [], unread: [] } },
  {
    page: "the conversation", draw: () => <Conversation onClose={() => {}} />, main: /^portal-lines/,
    whole: { late: [["The conversation"], ["This", "The options", "The map", "This"]], nothing: ["Write to Nora as you would to anybody."], unread: ["The conversation"] },
    parts: { late: [["This", "The options", "The map", "This"]], nothing: [], unread: ["This", "The options", "The map", "This", "Words waiting for your yes"] },
  },
  { page: "the jump box", draw: () => <Jump />, whole: { late: [["Some of the names"]], nothing: [], unread: ["Some of the names"] } },
];
/** The side of a page that is not shown is there, but nobody sees it. Where there is much to say, its heading stands for it. */
const said = (what: string, cut = "") => [...box.querySelectorAll(what)].filter((e) => !e.closest("[hidden]")).map((e) => (e.querySelector("h2, h3") ?? e).textContent!.replace(/\u200c/g, "").replace("Still loading: ", "").replace(cut, ""));
const seen = () => ({ late: said(".tacked"), nothing: said(".nothing"), unread: said(".note.bad", " can't be read right now.Try again") });
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
/** What stands there for each round of answers that are late, one after another. */
async function rounds() {
  const all: string[][] = [];
  for (let now; (now = seen()).late.length && all.length < 5; await pass(4_100)) { expect([now.nothing, now.unread]).toEqual([[], []]); all.push(now.late); }
  return all;
}
test.each(PAGES)("$page: what is still to come, what is nothing and what cannot be read each look like it", async ({ draw, whole, main, parts }) => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  jump.set(true);
  const start = async (how: (typeof ANSWERS)[number]) => { demo.answers.set(how); await show(draw); await pass(100); }, end = () => act(async () => root.unmount());
  await start("late");
  expect(await rounds()).toEqual(whole.late);
  await end();
  for (const how of ["nothing", "unread"] as const) {
    await start(how);
    expect(seen()).toEqual({ late: [], nothing: [], unread: [], [how]: whole[how] });
    if (how === "nothing") await end();
  }
  // One press asks for all of it again, and then it is there.
  demo.answers.set("now");
  if (whole.unread.length) await act(async () => again()!.click());
  await pass(500);
  // What is asked for only once something else is there comes a little after it.
  for (let more = 0; seen().late.length && more < 10; more++) await pass(100);
  expect(seen()).toEqual({ late: [], nothing: [], unread: [] });
  if (!parts) return;
  for (const how of ["late", "unread", "nothing"] as const) {
    demo.answers.set(how);
    await act(async () => void client.resetQueries({ predicate: ({ queryKey: [of, ...key] }) => of !== "installation" && !main!.test([of, ...key].join()) }));
    await pass(100);
    if (how === "late") expect(await rounds()).toEqual(parts.late);
    else expect(seen()).toEqual({ late: [], nothing: [], unread: [], [how]: parts[how] });
  }
});

test("where the rooms themselves are not read yet, what hangs on them is still to come", async () => {
  const asked = () => present({ person: people.you, operator: true });
  // Nothing is read while it is in doubt who is here. Set on TanStack itself, it would be undone by the next page that opens.
  const reads = async (draw: () => ReactNode, shapes: string[]) => {
    doubt();
    // Nor does the device know yet which groups they are in.
    localStorage.clear();
    await show(draw);
    await act(async () => void (await new Promise((go) => setTimeout(go, 50))));
    expect(seen()).toEqual({ late: shapes, nothing: [], unread: [] });
    await act(async () => { asked(); root.unmount(); });
  };
  await reads(() => <ThreadsPage />, ["Threads"]);
  await reads(() => <MusicPage />, ["The music"]);
  await show(() => <Panel />);
  await vi.waitFor(() => onceDone(() => expect(box.textContent).toContain("Sunday hikers")));
  doubt();
  await act(async () => void client.resetQueries({ queryKey: ["rooms"] }));
  await vi.waitFor(() => onceDone(() => expect(seen().late).toEqual(["Your rooms"])));
});

test("a thread the list has shown keeps its name while the rest of it is read, and the map has its shape beside its words", async () => {
  await show(() => <ThreadsPage />);
  await vi.waitFor(() => onceDone(() => expect(count(".threads .row")).toBe(8)));
  const listed = client.getQueryData(["threads", "unit-sample"]);
  await act(async () => root.unmount());
  demo.answers.set("late");
  await show(function Opened() { useState(() => client.setQueryData(["threads", "unit-sample"], listed)); return <ThreadPage id="thread-dinner" />; });
  expect([box.querySelector("h1")?.textContent, seen().late]).toEqual(["Find a place for Wednesday's dinner", ["This thread", "The map"]]);
  // What the list showed it asking says already what stands where, so that nothing changes sides when the rest comes.
  expect(box.querySelector(".cols")!.className).toBe("cols");
  await act(async () => root.unmount());
  await show(() => <CityMap />);
  expect(count(".map .tacked[data-like=map]")).toBe(1);
});

test("a search that cannot be made says so, and is not shown as one that found nothing", async () => {
  await show(() => <DocumentsPage tab="documents" />);
  const field = box.querySelector<HTMLInputElement>("#doc-search")!;
  demo.answers.set("unread");
  await type(field, "peak");
  await vi.waitFor(() => onceDone(() => expect(seen()).toEqual({ late: [], nothing: [], unread: ["Documents"] })));
  demo.answers.set("nothing");
  await type(field, "peaks");
  await vi.waitFor(() => onceDone(() => expect(seen()).toEqual({ late: [], nothing: ["Nothing matches."], unread: [] })));
  // That nothing was found for other words is no answer to these.
  demo.answers.set("late");
  await type(field, "the peak");
  expect(seen()).toEqual({ late: ["Documents"], nothing: [], unread: [] });
  demo.answers.set("now");
  await type(field, "peak");
  await vi.waitFor(() => onceDone(() => expect(count(".leaves > li")).toBeGreaterThan(0)));
  // What was found stays while somebody types on, so that it does not come and go with every letter.
  demo.answers.set("late");
  await type(field, "peaks and");
  expect([count(".leaves > li"), seen()]).toEqual([1, { late: [], nothing: [], unread: [] }]);
});

test("a small sheet tells a document that is not there from one that cannot be read, and neither is an empty page", async () => {
  await show(() => <DocumentsPage tab="documents" />);
  const under = () => [...new Set([...box.querySelectorAll(".leaf .small")].map((s) => s.textContent!.split(" · ").at(-1)))];
  // The page settles before it is looked at: what throws inside of `act` takes the redraw that waits there with it.
  const sheets = (whole: number, cut: number, unread: number) => settles(() => expect([count(".paper .swap"), count(".nocopy:not(:has(.lucide-circle-alert))"), count(".nocopy .lucide-circle-alert")]).toEqual([whole, cut, unread]));
  await sheets(SHEETS.length, 0, 0);
  for (const [how, cut, unread, says] of [["nothing", SHEETS.length, 0, "Not there for you"], ["unread", 0, SHEETS.length, "The preview can't be read"]] as const) {
    demo.answers.set(how);
    await act(async () => void client.resetQueries({ predicate: (q) => /^documents,doc/.test(q.queryKey.join()) }));
    await sheets(0, cut, unread);
    expect(under()).toEqual([says]);
  }
});

test("the jump box says that a name cannot be read although another list has no route, and of that list alone nothing", async () => {
  jump.set(true);
  const asked = async () => {
    await show(() => <Jump />);
    await type(box.querySelector<HTMLInputElement>(".jump input")!, "zzz");
    await settles(() => expect(client.isFetching()).toBe(0));
    await settles(() => expect(seen().late).toEqual([]));
    return box.querySelector(".jumpsays")?.textContent;
  };
  instead(/\/v1\/graph\/threads$/, unserved);
  expect(await asked()).toBe("Nothing matches.");
  await act(async () => root.unmount());
  instead(/\/v1\/files\/documents$/, cannot);
  expect([await asked(), seen().unread]).toEqual([expect.anything(), ["Some of the names"]]);
});

test("beliefs have their shape while the rooms they are kept by are still read", async () => {
  held(/\/v1\/management\/rooms$/, []);
  await show(() => <YouPage view="beliefs" show={() => {}} />);
  await tick();
  expect(seen()).toEqual({ late: ["What Nora believes about you"], nothing: [], unread: [] });
});

test("the menu says nothing of who is where while no route serves it", async () => {
  instead(/\/v1\/presence\/positions$/, unserved);
  await show(() => <NowMap />);
  await settles(() => expect([client.getQueryState(["positions"])?.status, box.textContent]).toEqual(["error", ""]));
});

test("where a person shares no room with the viewer, that is said", async () => {
  instead(/\/v1\/management\/rooms$/, () => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: [], complete: true, next_cursor: null, order: "" } })));
  await show(() => <PersonPage id="person-mei" />);
  await settles(() => expect([...box.querySelectorAll(".blk")].find((b) => b.querySelector("h2")?.textContent === "Rooms you share")?.textContent).toBe("Rooms you shareThere is nothing here yet."));
});

test("beside the map it is said that the rooms cannot be read", async () => {
  instead(/\/v1\/management\/rooms$/, cannot);
  await show(() => <Panel />);
  await settles(() => expect(seen().unread).toContain("Your rooms"));
});

test("the shape of a whole page and of a document is announced, and that of a part is not", async () => {
  demo.answers.set("late");
  const announced = () => [...box.querySelectorAll("[role=status]")].filter((e) => e.matches(".waiting, .tacked span")).map((e) => e.textContent!.replace(/\u200c/g, "").replace("Still loading: ", ""));
  // The list of rooms has its name, so the whole page is only waited for while that is read as well.
  held(/\/v1\/management\/rooms$/, []);
  await show(() => <RoomPage id="room-hikers" />);
  expect(announced()).toEqual(["This room"]);
  await act(async () => root.unmount());
  await show(() => <DocumentPage id="doc-hill" />);
  expect(announced()).toEqual(["This document"]);
  await act(async () => root.unmount());
  await show(() => <DocumentsPage tab="documents" />);
  expect([count(".tacked") > 0, announced()]).toEqual([true, []]);
});

test("the list of threads keeps its shape until it is known whether words wait above it", async () => {
  const come = held(/\/v1\/graph\/drafts$/, []);
  await show(() => <ThreadsPage />);
  await settles(() => expect(client.getQueryData(["threads", "unit-sample"])).toBeDefined());
  await tick();
  expect([count(".threads .row"), seen().late]).toEqual([0, ["Threads"]]);
  await act(async () => come());
  await settles(() => expect([count(".threads .row"), seen().late]).toEqual([8, []]));
});

test("a list that is there does not wait long for words that stay away", async () => {
  const come = held(/\/v1\/graph\/drafts$/, []);
  await show(() => <ThreadsPage />);
  await settles(() => expect(count(".threads .row")).toBe(8));
  await act(async () => come());
});

test("words that wait do not come above the shape of a list still read, and move it", async () => {
  instead(/\/v1\/graph\/drafts$/, () => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: [{ id: "draft-x", room: { id: "room-hikers", name: "Sunday hikers" }, platform: "signal", said_as: "Ines", text: "Nine on Sunday.", until: "2999-01-01T09:00:00Z", state: "waiting", reason: null, made_at: new Date().toISOString(), approved_at: null, settled_at: null, message: null }], complete: true, next_cursor: null, order: "" } })));
  const come = held(/\/v1\/graph\/threads$/, []);
  await show(() => <ThreadsPage />);
  await settles(() => expect(client.getQueryData(["draft", "newest"])).toBeDefined());
  await tick();
  expect([count(".drafts"), seen().late]).toEqual([0, ["Threads"]]);
  await act(async () => come());
  await settles(() => expect([count(".drafts"), seen().late]).toEqual([1, []]));
});

test("on a room's page what stands under something still read is told to wait for it", async () => {
  const threads = held(/\/v1\/graph\/threads$/, []), members = held(/\/v1\/management\/rooms\/[^/]+\/members$/, []);
  await show(() => <RoomPage id="room-hikers" />);
  const told = () => [box.querySelector(".cols")?.hasAttribute("data-above"), box.querySelector(".cols")?.hasAttribute("data-people"), count("span.who-here.waits")];
  await settles(() => expect(told()).toEqual([true, true, 1]));
  await act(async () => members());
  await settles(() => expect(told()).toEqual([true, false, 0]));
  await act(async () => threads());
  await settles(() => expect(told()).toEqual([false, false, 0]));
});

/** Fails each address the first time it is asked and never answers it after that, and tells how often each was asked. */
function lost(path: RegExp) {
  const asked: Record<string, number> = {};
  const own: (typeof put)[number] = ["GET", path, (_m, _r, url) => {
    // What is coming is asked from the moment of asking on, which is one address for this.
    const address = url.search.replace(/since=[^&]*/, "since");
    return (asked[address] = (asked[address] ?? 0) + 1) > 1 ? new Promise<Response>(() => {}) : cannot();
  }];
  put.push(own);
  routes.unshift(own);
  return () => Object.values(asked);
}
/** The reads in this state. */
const reads = (that: (state: { status: string; fetchStatus: string; errorUpdateCount: number }) => boolean) => client.getQueryCache().findAll({ predicate: (query) => that(query.state) }).length;
/** What the stylesheet puts out of sight on a narrow page of a room. No style is loaded in a test, so its rules are read and matched against what is drawn. */
function outOfSight(what: string) {
  const css = readFileSync(join(import.meta.dirname, "../styles.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const unseen = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, of, sets]) => /\.of-room\b/.test(of!) && /(display:\s*none|visibility:\s*hidden)/.test(sets!)).flatMap(([, of]) => of!.split(/,(?![^()]*\))/).map((of) => of.trim()));
  return [...box.querySelectorAll(what)].map((el) => unseen.some((rule) => !!el.closest(rule)));
}

test("on a narrow room page the people, the papers and the faces that lead to them are out of sight until what stands above them is first read", async () => {
  const come = held(/\/v1\/graph\/threads$/, []);
  await show(() => <RoomPage id="room-hikers" />);
  const unseen = () => [outOfSight("button.who-here"), outOfSight(".cols > .side"), outOfSight(".papers")];
  await settles(() => expect(unseen()).toEqual([[true], [true], [true, true]]));
  await act(async () => come());
  await settles(() => expect(unseen()).toEqual([[false], [false], [false, false]]));
});

test("while a room's events are first read a shape stands under its threads, and not before they are there to stand under", async () => {
  // Both are reads of threads: what is coming is asked from a moment on.
  let events = () => {}, threads = () => {};
  const late = [new Promise<void>((go) => { events = go; }), new Promise<void>((go) => { threads = go; })] as const;
  const own: (typeof put)[number] = ["GET", /\/v1\/graph\/threads$/, async (_m, _r, url) => {
    await late[url.searchParams.has("since") ? 0 : 1];
    return new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: [], complete: true, next_cursor: null, order: "" } }));
  }];
  put.push(own);
  routes.unshift(own);
  await show(() => <RoomPage id="room-hikers" />);
  await settles(() => expect([seen().late.includes("Threads"), seen().late.includes("Events")]).toEqual([true, false]));
  await act(async () => threads());
  await settles(() => expect([seen().late.includes("Threads"), seen().late.includes("Events")]).toEqual([false, true]));
  await act(async () => events());
  await settles(() => expect(seen().late.includes("Events")).toBe(false));
});

test("a read of a room's events, threads or people that failed and is asked again holds nothing back", async () => {
  lost(/\/v1\/graph\/threads$/);
  lost(/\/v1\/management\/rooms\/[^/]+\/members$/);
  await show(() => <RoomPage id="room-hikers" />);
  await settles(() => expect(reads((state) => state.status === "error")).toBe(3));
  await act(async () => void client.refetchQueries({ predicate: (query) => query.state.status === "error" }));
  await tick();
  expect(reads((state) => state.errorUpdateCount > 0 && state.fetchStatus === "fetching")).toBe(3);
  expect([box.querySelector(".cols")?.hasAttribute("data-above"), box.querySelector(".cols")?.hasAttribute("data-people"), count("span.who-here.waits"), count(".scene"), seen().late.includes("Events")]).toEqual([false, false, 0, 0, false]);
});

test("positions that could not be read have no shape while they are asked again", async () => {
  const asked = lost(/\/v1\/presence\/positions$/);
  await show(() => <Panel />);
  await settles(() => expect(client.getQueryState(q.positions.queryKey)?.status).toBe("error"));
  await act(async () => void client.refetchQueries({ queryKey: q.positions.queryKey }));
  await tick();
  expect([asked(), count(".tacked[data-like=line]"), count(".list > li > .tacked[data-like=list]")]).toEqual([[2], 0, 0]);
});

test("the list of threads and the words that wait are each asked for once, though both fail", async () => {
  const threads = lost(/\/v1\/graph\/threads$/), drafts = lost(/\/v1\/graph\/drafts$/);
  await show(() => <ThreadsPage />);
  await settles(() => expect([count(".note.bad"), seen().late]).toEqual([2, []]));
  await tick();
  expect([threads(), drafts()]).toEqual([[1], [1]]);
});

test("while positions are read, whoever has none is left a row and each line that says where somebody is has its shape", async () => {
  const come = held(/\/v1\/presence\/positions$/, []);
  await show(() => <Panel />);
  const shapes = () => [count(".li .tacked[data-like=line]") > 0, count(".list > li > .tacked[data-like=list]")];
  await settles(() => expect(shapes()).toEqual([true, 1]));
  await act(async () => pickPlace("place-pitch"));
  await settles(() => expect(count(".hereline .tacked[data-like=line]")).toBe(1));
  await act(async () => { showEveryone(); root.unmount(); });
  // Somebody whose day the record holds has a line under their name, and a small one beside the map.
  await show(() => <PersonPage id="person-theo" />);
  await settles(() => expect(count(".top ~ * div.soft > .tacked[data-like=line], div.soft > .tacked[data-like=line]")).toBeGreaterThan(0));
  // On a phone the map stands above all the rest, so its place is kept.
  expect(count(".scene .tacked[data-like=map]")).toBe(1);
  await act(async () => root.unmount());
  await show(() => <RoomPage id="room-hikers" />);
  await settles(() => expect([count(".blk .li .tacked[data-like=line]") > 1, count(".scene .tacked[data-like=map]")]).toEqual([true, 1]));
  await act(async () => come());
  await settles(() => expect([count(".tacked[data-like=line]"), count(".tacked[data-like=map]")]).toEqual([0, 0]));
});

test.each(["person-theo", "person-ravi"])("until it is known whether %s has a map, which stands above all the rest on a phone, only shapes stand under their name", async (id) => {
  const enough = waitEnds((ms) => ms === 1_500), come = held(/\/v1\/presence\/positions$/, []);
  await show(() => <PersonPage id={id} />);
  // All but the positions, and what waits for them, has been answered.
  await settles(() => expect([client.getQueryState(["positions"])?.status, client.isFetching({ predicate: ({ queryKey }) => queryKey[0] !== "positions" })]).toEqual(["pending", 0]));
  const real = () => count(".cols.of-person :is(h2, li, a, .note, .stat)");
  const shapes = () => [count(".scene .tacked"), count(".cols.of-person .tacked") > 1];
  expect([real(), shapes()]).toEqual([0, [1, true]]);
  // One that hangs does not hold the page for long.
  await enough();
  await settles(() => expect([real() > 0, shapes()]).toEqual([true, [0, false]]));
  await act(async () => come());
  await settles(() => expect(real()).toBeGreaterThan(0));
});

test("on a person's page what is coming and the threads under it come together, so neither moves the other", async () => {
  await show(() => <PersonPage id="person-theo" />);
  // The pictures have a heading of their own under both.
  const parts = () => [count(".cols > :first-child > .blk > .tacked"), count(".cols > :first-child h2")];
  await settles(() => expect(parts()).toEqual([0, 3]));
  const come = held(/\/v1\/graph\/threads$/, []);
  await act(async () => void client.resetQueries({ queryKey: ["threads"] }));
  await settles(() => expect(parts()).toEqual([1, 1]));
  await act(async () => come());
  await settles(() => expect(parts()).toEqual([0, 3]));
});

test("what stands under a list that is still read waits for it", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  demo.answers.set("late");
  await show(() => <Beside><ManagePage view="people" /></Beside>);
  await pass(100);
  for (let more = 0; seen().late.length && more < 5; more++) {
    expect(count(".another")).toBe(0);
    await pass(4_100);
  }
  await pass(500);
  expect([seen().late, count(".another")]).toEqual([[], 1]);
});

test("the jump box says that a name may still come or cannot be read, and that there is none only once all have answered", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  jump.set(true);
  demo.answers.set("late");
  await show(() => <Jump />);
  const field = box.querySelector<HTMLInputElement>(".jump input")!, found = () => said(".jump li .jn");
  await type(field, "pictures");
  expect(found()).toContain("Pictures");
  await type(field, "health");
  expect(found()).toContain("Health");
  await type(field, "ravi person");
  expect([found(), seen()]).toEqual([["Ask Nora: ravi person"], { late: ["Some of the names"], nothing: [], unread: [] }]);
  await pass(4_100);
  expect([found(), seen()]).toEqual([["Ravi", "Ask Nora: ravi person"], { late: [], nothing: [], unread: [] }]);
  demo.answers.set("nothing");
  await act(async () => void client.resetQueries({ queryKey: ["people"] }));
  await pass(100);
  expect([found(), seen()]).toEqual([["Ask Nora: ravi person"], { late: [], nothing: ["Nothing matches."], unread: [] }]);
  demo.answers.set("unread");
  await act(async () => void client.resetQueries({ queryKey: ["people"] }));
  await pass(100);
  expect([found(), seen()]).toEqual([["Ask Nora: ravi person"], { late: [], nothing: [], unread: ["Some of the names"] }]);
  // Whoever asks again goes on typing.
  demo.answers.set("now");
  await act(async () => again()!.click());
  await pass(100);
  expect([found(), document.activeElement]).toEqual([["Ravi", "Ask Nora: ravi person"], field]);
});

test("the jump box says that not everybody can be shown, rather than that nobody was found", async () => {
  jump.set(true);
  const alone: Parameters<typeof routes.unshift>[0] = ["GET", /\/identities$/, () => new Response(JSON.stringify({ outcome: "ok", when: "", payload: { items: [{ ...people.you, self: true, look: null }], complete: false, next_cursor: null, order: "" } }))];
  routes.unshift(alone);
  await show(() => <Jump />);
  await vi.waitFor(() => onceDone(() => expect(seen().late).toEqual([])));
  await type(box.querySelector<HTMLInputElement>(".jump input")!, "ravi person");
  expect([box.querySelector(".jumpsays")?.textContent, seen().nothing]).toEqual(["Not everybody can be shown now.", []]);
  routes.splice(routes.indexOf(alone), 1);
});

test("one press asks again for everything on the page that failed, and nothing is offered where that would not help", async () => {
  demo.answers.set("unread");
  await show(() => <YouPage view="control" show={() => {}} />);
  await vi.waitFor(() => onceDone(() => expect(count(".note.bad")).toBeGreaterThan(3)));
  demo.answers.set("late");
  await act(async () => again()!.click());
  await vi.waitFor(() => onceDone(() => expect([count(".tacked") > 3, count(".note.bad")]).toEqual([true, 0])));
  for (const [error, offered] of [[new Unavailable(), true], [new SignedOut(), false]] as const) {
    await act(async () => root.unmount());
    await show(() => <ReadNotice error={error} what="This" />);
    expect([count(".note.bad"), !!again()]).toEqual([1, offered]);
  }
  // What no route serves yet is no fault.
  await act(async () => root.unmount());
  await show(() => <ReadNotice error={new Unserved()} what="This" />);
  expect([count(".note"), count("button"), box.textContent]).toEqual([0, 0, "This can't be shown here yet."]);
  // Without a way to Nora a press would only take the note away.
  await act(async () => root.unmount());
  await show(() => <ReadNotice error={new Unavailable()} what="This" />);
  await act(async () => demo.offline.set(true));
  expect(again()!.disabled).toBe(true);
  await act(async () => demo.offline.set(false));
  expect(again()!.disabled).toBe(false);
});

test("what no route serves is not asked for again by a press meant for something else", async () => {
  const asked = { never: 0, once: 0 };
  await show(function Both() {
    const never = useQuery({ queryKey: ["never"], queryFn: () => { asked.never++; throw new Unserved("w"); } }), once = useQuery({ queryKey: ["once"], queryFn: () => { asked.once++; throw new Unavailable("w"); } });
    return <><ReadNotice error={never.error} what="This" /><ReadNotice error={once.error} what="That" /></>;
  });
  await vi.waitFor(() => onceDone(() => expect([count(".unserved"), count(".note.bad"), count("button")]).toEqual([1, 1, 1])));
  await act(async () => again()!.click());
  await vi.waitFor(() => onceDone(() => expect(asked).toEqual({ never: 1, once: 2 })));
});

test("what was there before stays with its note, and is not asked for twice at a time", async () => {
  const answer = vi.fn().mockRejectedValueOnce(new Unavailable("w")).mockReturnValue(new Promise(() => {}));
  await show(function Kept() { return <ReadNotice error={useQuery({ queryKey: ["kept"], queryFn: answer, initialData: 1, staleTime: 0 }).error} what="This" />; });
  await vi.waitFor(() => onceDone(() => expect(again()?.disabled).toBe(false)));
  await act(async () => again()!.click());
  await vi.waitFor(() => onceDone(() => expect(again()!.disabled).toBe(true)));
  await act(async () => again()!.click());
  expect([count(".note.bad"), answer.mock.calls.length]).toEqual([1, 2]);
});

test("what takes the place of a shape goes on in its beat, and one that comes later begins its own", async () => {
  vi.useFakeTimers({ toFake: ["performance"] });
  const since = () => box.querySelector<HTMLElement>(".tacked")!.style.getPropertyValue("--since");
  let shape: ReactNode = <Waiting key="a" what="This" />;
  const Shape = () => shape;
  const put = (next: ReactNode) => act(async () => { shape = next; root.render(<Shape />); });
  await act(async () => { (root = createRoot(box)).render(<Shape />); });
  expect(since()).toBe("0ms");
  vi.advanceTimersByTime(700);
  await put(<Waiting key="b" what="That" />);
  expect(since()).toBe("-700ms");
  await put(null);
  vi.advanceTimersByTime(700);
  await put(<Waiting key="c" what="More" />);
  expect(since()).toBe("0ms");
  vi.useRealTimers();
});
