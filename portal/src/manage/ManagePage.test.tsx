import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import type { Action, Change, Place, Statement } from "../api/managed";
import type { View } from "./views";

vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a> }));
// The glass window of the proof as a plain one: what is tried here is what it is given and what it does.
vi.mock("glisse", () => ({
  Modal: ({ open, onOpenChange, children }: { open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode }) => (open ? <div role="dialog">{children}<button onClick={() => onOpenChange(false)}>leave</button></div> : null),
}));

let root: Root | undefined, box: HTMLElement;
/** A statement without the place that it stands on. */
type StatementItem = Omit<Statement, "resource">;
type Known = Schemas["PersonItem"];
type Reads = { places?: (all: Place[]) => Place[]; statements?: (all: Statement[], place: string) => StatementItem[]; people?: (all: Known[], within: string) => Known[] | null };
/** The page over a fresh sample, or over what is made of it, whose person proved who they are just now unless said otherwise. */
async function open(view: View = "people", { proven = true, until = ".soul, .room", places, statements, people }: Reads & { proven?: boolean; until?: string } = {}) {
  const { ManagePage } = await import("./ManagePage");
  const { ProofAsked } = await import("../shell/proof");
  const { session } = await import("../shell/session");
  const { access, standing } = await import("../api/sample/manage");
  const { onAnnounce } = await import("../api/sample/state");
  if (proven) await access.prove();
  // Opened again in one test, it is made of the sample itself and not of what was made of it before.
  if (vi.isMockFunction(standing.people)) standing.people.mockRestore();
  const { places: all, on, people: known } = standing;
  if (places) vi.spyOn(standing, "places").mockImplementation(() => places(all()));
  if (statements) vi.spyOn(standing, "on").mockImplementation((at) => statements(on(at), at).map((s) => ({ ...s, resource: at })));
  // As in Nora, whoever holds something in a place is among the people there. Null is what cannot be read.
  const below = (id: string): string[] => [id, ...standing.places().filter((p) => p.parent === id).flatMap((p) => below(p.id))];
  vi.spyOn(standing, "people").mockImplementation((within) => {
    const there = people ? people(known(within), within) : known(within);
    if (!there) throw new Error("unavailable");
    const holding = below(within).flatMap((place) => standing.on(place)).flatMap((s): Known[] => (s.subject === "anyone" ? [] : [{ ...s.subject, suspended: false, ready: true, accounts: [], member_lists: [] }]));
    return [...new Map([...holding, ...there].map((p) => [p.id, p])).values()];
  });
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  onAnnounce(() => void client.invalidateQueries());
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><ManagePage view={view} /><ProofAsked /></QueryClientProvider>));
  // Who is there and what stands for them are two reads, and the page shows the first that comes.
  await sees(() => { expect(box.querySelector(until)).not.toBeNull(); expect(client.isFetching()).toBe(0); });
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  return { manage: vi.spyOn(access, "change"), access, standing, client };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
/** Chooses something, and does it once it was said who gets or loses what. */
const make = async (el: Element | null | undefined) => { await press(el); await press(button(box, "Change it")); };
/** What was asked of Nora, each as the one statement that it writes or takes back. */
const ops = (manage: { mock: { calls: [{ kind: string; effect: string; subject: string; actions: Action[]; resource: string }][] } }) => manage.mock.calls.map(([op]) => ({ kind: op.kind === "retract" ? `retract_${op.effect}` : op.effect, subject: op.subject, actions: op.actions, place: op.resource }));
const row = (name: string) => [...box.querySelectorAll(".soul")].find((r) => r.querySelector("b")?.textContent === name)!;
/** What each room's knot says of somebody, and what the line through it says. */
const knots = (name: string, what = "data-given") => [...row(name).querySelectorAll("td")].map((td) => td.getAttribute(what));
/** The choice for one place in the opened row. */
const at = (place: string) => [...box.querySelectorAll(".where > li")].find((li) => li.querySelector("b")?.textContent === place)!;
const chosen = (place: string) => at(place).querySelector("[aria-pressed=true]")?.textContent;

const souls = () => [...box.querySelectorAll(".soul:not(.any) b")].map((b) => b.textContent);
const find = (name: string) => act(async () => {
  const field = box.querySelector<HTMLInputElement>("input[type=search]")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, name);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});
/** What the people's part says of what is going on, but for what is wrong with it. */
const said = () => [...box.querySelectorAll(".blk > [role=status]:not(.note)")].map((p) => p.textContent);
/** The page with Nora herself asked, who answers as the sample would unless `instead` does. */
async function real(reads: Reads, instead: (url: URL, body: string) => Response | Promise<Response | null> | null = () => null, until?: string) {
  const asked: string[] = [];
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("fetch", async (request: Request) => { asked.push(request.url); return (await instead(new URL(request.url), await request.clone().text())) ?? (await import("../api/sample/fetch")).sampleFetch(request); });
  return { asked, ...(await open("people", { ...reads, proven: false, ...(until && { until }) })) };
}

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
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

const NONE = Array(6).fill("none");
const unproven = { proven: false };

test("everyone stands against every room with what was given there, and what was given for all of a place beside it", async () => {
  await open();
  expect([knots("Theo"), knots("Theo", "data-over")]).toEqual([NONE, Array(6).fill("talk")]);
  expect([knots("Ada"), knots("Ada", "data-over")]).toEqual([["none", "none", "none", "talk", "none", "none"], ["none", "none", "look", "look", "look", "none"]]);
  expect(knots("Bo", "data-over")).toEqual(Array(6).fill("shut"));
  // What stands beneath a deny is still shown, for it is still written.
  expect(knots("Bo")[1]).toBe("talk");
  expect(row("Bo").textContent).toContain("Shut out of Friends");
  expect(row("Ada").textContent).toContain("Crag club and 1 more");
  expect(row("Ada").querySelector(".small[title]")!.getAttribute("title")).toBe("Crag club, #topos in Crag club");
  expect(knots("Anyone else")).toEqual(["none", "none", "speak", "none", "none", "none"]);
});

test("the first change asks for proof, goes on by itself once it is given, and is said not to be in force until it is", async () => {
  const { manage } = await open("people", unproven);
  await press(row("Jonas").querySelector("button"));
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(knots("Jonas")[1]).toBe("none");
  await press(button(box.querySelector("[role=dialog]")!, "Use your passkey"));
  await sees(() => expect(knots("Jonas")[1]).toBe("talk"));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  expect(at("Flat 12").textContent).toContain("Not in force yet");
  // Asked again after the proof, it is the same operation.
  expect(manage).toHaveBeenCalledTimes(2);
  expect(new Set(manage.mock.calls.map(([{ id }]) => id)).size).toBe(1);
  await sees(() => expect(at("Flat 12").textContent).not.toContain("Not in force yet"));
});

test("what goes on after the proof is what was read before it, once: where somebody else was first meanwhile, nothing is written over", async () => {
  const { manage, access } = await open("people", unproven);
  await press(row("Jonas").querySelector("button"));
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await access.prove();
  await act(async () => void (await access.change({ id: "other", kind: "grant", their_proofs: null, effect: "allow", subject: "person-jonas", actions: ["view"], resource: "room-flat", revision: "nothing" })));
  await sees(() => expect(knots("Jonas")[1]).toBe("look"));
  await press(button(box.querySelector("[role=dialog]")!, "Use your passkey"));
  await sees(() => expect(at("Flat 12").querySelector("[role=alert]")?.textContent).toContain("Somebody else changed this"));
  const sent = manage.mock.calls.map(([op]) => op).filter(({ id }) => id !== "other");
  expect([sent.length, sent[1]]).toEqual([2, sent[0]]);
  expect(knots("Jonas")[1]).toBe("look");
});

test("left when the proof is asked for half way, it is said that part of it was done", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: "next" })).mockImplementationOnce(async () => "unproven");
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button(box, "leave"));
  await sees(() => expect(at("#general").querySelector("[role=alert]")?.textContent).toContain("Only part of this was done"));
});

test("without the proof nothing is changed, and nothing is said to have gone wrong", async () => {
  await open("people", unproven);
  await press(row("Jonas").querySelector("button"));
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button(box, "leave"));
  expect(box.querySelector("[role=alert]")).toBeNull();
  expect(knots("Jonas")[1]).toBe("none");
});

test("what a member list gives cannot be taken back: that is said first, and only then are they shut out", async () => {
  const { manage, access } = await open(), { statementList } = await import("../api/sample/manage");
  // Somebody gave it as well, and taking that back leaves what the list holds.
  const revision = statementList("room-flat").payload!.items.find((s) => s.subject !== "anyone" && s.subject.id === "person-lin")!.revision;
  await act(async () => void (await access.change({ id: "given", kind: "grant", their_proofs: null, effect: "allow", subject: "person-lin", actions: ["speak"], resource: "room-flat", revision })));
  await sees(() => expect(row("Lin").querySelectorAll("td")[1]!.hasAttribute("data-pending")).toBe(false));
  manage.mockClear();
  await press(row("Lin").querySelector("button"));
  await press(button(at("Flat 12"), "Not set"));
  expect(manage).not.toHaveBeenCalled();
  expect(at("Flat 12").textContent).toContain("comes from the room's member list");
  await press(button(at("Flat 12"), "Shut them out"));
  // While one act is going on no other is begun.
  await press(button(at("Sunday hikers"), "Talk"));
  await sees(() => expect(box.querySelector("[aria-busy=true]")).toBeNull());
  expect(ops(manage).map((op) => op.kind)).toEqual(["deny", "retract_allow"]);
  expect(knots("Lin")[1]).toBe("shut");
  expect(at("Flat 12").querySelector("[role=status]")).toBeNull();
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(chosen("Flat 12")).toBe("Talk"));
});

test("where something else still allows what was taken back, that is said", async () => {
  await open();
  await press(row("Ada").querySelector("button"));
  await make(button(at("#topos"), "Not set"));
  await sees(() => expect(at("#topos").textContent).toContain("Something else still allows: Look."));
  await press(row("Jonas").querySelector("button"));
  await make(button(at("#lifts"), "Not set"));
  await sees(() => expect(knots("Jonas")).toEqual(NONE));
  expect(at("#lifts").querySelector("[role=status]")).toBeNull();
});

test("what was chosen to be allowed again is not said to be allowed by something else", async () => {
  await open();
  await press(row("Bo").querySelector("button"));
  await make(button(at("All of Friends"), "Talk"));
  await sees(() => expect(chosen("All of Friends")).toBe("Talk"));
  await sees(() => expect(box.querySelector("[aria-busy=true]")).toBeNull());
  expect(at("All of Friends").querySelector("[role=status]")).toBeNull();
});

test("shutting somebody out of all of a place is asked first", async () => {
  await open();
  await press(row("Jonas").querySelector("button"));
  await press(button(at("All of Friends"), "Shut out"));
  expect(at("All of Friends").textContent).toContain("Nora stops answering Jonas in all of Friends");
  expect(knots("Jonas", "data-over")).toEqual(NONE);
  await press(button(at("All of Friends"), "Shut them out"));
  await sees(() => expect(knots("Jonas", "data-over")).toEqual(Array(6).fill("shut")));
  expect(at("#lifts").textContent).toContain("Shut out in all of Friends");
  expect(at("All of Friends").textContent).toContain("Shut out here");
});

test("a change that gets no answer half way says that part of it was done and that the rest is not known", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: "next" })).mockImplementationOnce(async () => ({ outcome: "unavailable" }));
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(at("#general").querySelector("[role=alert]")?.textContent).toContain("it isn't known whether that was done too"));
});

test("where the way to Nora is lost at a later step, that is said as well", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: "next" })).mockImplementationOnce(async () => { throw new TypeError("no way to Nora"); });
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(at("#general").querySelector("[role=alert]")?.textContent).toContain("it isn't known whether that was done too"));
});

/** One person's statement as Nora gives it. */
const says = (name: string, action: Action, more: Partial<StatementItem> = {}): StatementItem =>
  ({ subject: { id: `person-${name.toLowerCase()}`, name }, action, effect: "allow", sources: [{ kind: "authored", resource: null }], since: "2026-12-01T00:00:00Z", in_force: true, revision: "one", ...more });
const both = (name: string, more: Partial<StatementItem> = {}) => (["view", "speak"] as const).map((action) => says(name, action, more));
/** Nothing but these statements, by the place they stand on. */
const only = (all: Record<string, StatementItem[]>) => (_: Statement[], at: string) => all[at] ?? [];
const WORK: Place = { id: "place-work", kind: "workspace", name: "Home", parent: null, actions: ["delegate", "manage_grants"], origin: "declared", retired: false, platform: null, primary: null, listing: null, settings: null };
const under = (all: Place[]) => [...all.map((p) => (p.kind === "unit" ? { ...p, parent: WORK.id } : p)), WORK];
/** What is drawn of the line through each room, from the stretches that each path has. */
const line = (name: string) => {
  const through: string[][] = [];
  for (const path of row(name).querySelectorAll(".run path")) for (const [, x] of path.getAttribute("d")!.matchAll(/M(\d+)/g)) (through[Math.floor(+x! / 100)] ??= []).push(path.getAttribute("data-over")!);
  return through.map((all) => all.join("+"));
};

test("whoever may only add people is told that the rest is not shown to them, and nobody is said to have nothing", async () => {
  await open("people", { places: (all) => all.map((p) => ({ ...p, actions: ["manage_members"] })) });
  expect(box.querySelector(".note")!.textContent).toContain("What was given for Friends is shown only to those who decide it");
  expect(box.querySelectorAll(".soul td, .soul .i")).toHaveLength(0);
  expect(box.textContent).not.toContain("Nothing yet");
  await press(row("Jonas").querySelector("button"));
  expect(at("#lifts").textContent).toContain("Not shown to you");
  expect(box.querySelector(".person1")!.textContent).not.toContain("Looks after");
  expect(box.querySelectorAll(".person1 [aria-pressed], .person1 [role=switch]")).toHaveLength(0);
});

test("whoever chooses who looks after it and nothing else reads the rest in words", async () => {
  await open("people", { places: (all) => all.map((p) => ({ ...p, actions: ["delegate"] })) });
  await press(row("Jonas").querySelector("button"));
  expect(at("#lifts").querySelector(".st")!.textContent).toBe("Talk");
  expect(box.querySelectorAll(".person1 [aria-pressed]")).toHaveLength(0);
  expect(box.querySelectorAll(".person1 [role=switch]")).toHaveLength(3);
});

test("a line is drawn for a server that has one room, wherever its rooms come in the answer", async () => {
  await open("people", { places: (all) => all.filter((p) => !["room-crag-topos", "room-crag-lifts"].includes(p.id)).reverse(), statements: only({ "place-crag": both("Jonas"), "place-friends": both("Lin", { effect: "deny" }) }) });
  expect([...box.querySelectorAll("thead tr:last-child th")].slice(1).map((th) => th.textContent)).toEqual(["Kyoto in March", "#general", "Flat 12", "Sunday hikers"]);
  expect(line("Jonas")).toEqual(["none", "talk", "none", "none"]);
  expect(line("Lin")).toEqual(Array(4).fill("shut"));
});

test("the rooms of one server stand together, however the answer orders them", async () => {
  await open("people", { places: (all) => [...all].sort((a, b) => a.name!.localeCompare(b.name!)) });
  expect([...box.querySelectorAll("thead tr:last-child th")].slice(1).map((th) => th.textContent)).toEqual(["#general", "#lifts", "#topos", "Flat 12", "Kyoto in March", "Sunday hikers"]);
  expect(box.querySelectorAll(".servers th")).toHaveLength(1);
});

test("many people are drawn a page at a time, and one can be found among all of them", async () => {
  const many = Array.from({ length: 120 }, (_, i): Known => ({ id: `person-${i}`, name: `Person ${i}`, suspended: false, ready: true, accounts: [], member_lists: [] }));
  await open("people", { people: () => many, statements: only({}) });
  expect(box.querySelectorAll(".soul:not(.any)")).toHaveLength(50);
  await press(button(box, "Show more people"));
  await sees(() => expect(box.querySelectorAll(".soul:not(.any)")).toHaveLength(100));
  await find("person 119");
  await sees(() => expect(souls()).toEqual(["Person 119"]));
  expect(row("Person 119").textContent).toContain("Nothing yet");
});

/** Nobody but those who hold something. */
const alone = () => [];
/** So many people, each with something in one room. */
const crowd = (n: number) => Array.from({ length: n }, (_, i) => both(`Person ${String(i).padStart(3, "0")}`)).flat();

test("of a great many people so many are read at a time, nobody moves meanwhile, and one not read yet is asked for by name", async () => {
  const { asked } = await real({ people: alone, statements: only({ "room-flat": crowd(120), "place-friends": [says("Person 119", "delegate")] }) });
  const first = souls();
  expect(first).toHaveLength(50);
  // Whoever looks after it is said though their own row was not read yet.
  await sees(() => expect(box.querySelector(".top")!.textContent).toContain("Looked after by Person 119"));
  expect(box.textContent).not.toContain("Only people who were given something");
  expect(asked.filter((url) => url.includes("cursor"))).toEqual([]);
  await find("person 119");
  await sees(() => expect(souls()).toEqual(["Person 119"]));
  expect(knots("Person 119")[1]).toBe("talk");
  // A name is in no address, for those are logged.
  expect(asked.some((url) => /119/.test(decodeURIComponent(url)))).toBe(false);
  await find("nobody");
  await sees(() => expect(said()).toEqual(["Nobody here has that name."]));
  await find("");
  expect(souls()).toEqual(first);
  await press(button(box, "Show more people"));
  await sees(() => expect(souls()).toHaveLength(100));
  await press(button(box, "Show more people"));
  await sees(() => expect(souls()).toHaveLength(120));
  expect(souls().slice(0, 50)).toEqual(first);
  expect(button(box, "Show more people")).toBeUndefined();
});

test("that nobody has a name is said only once Nora has answered for that name", async () => {
  const waiting: (() => void)[] = [];
  await real({ people: alone, statements: only({ "room-flat": crowd(120) }) }, (_, body) => (body.includes("Person 11") ? new Promise((done) => { waiting.push(() => done(null)); }) : null));
  await find("nobody");
  await sees(() => expect(said()).toEqual(["Nobody here has that name."]));
  await find("Person 11");
  // Until then those who were read already are looked through, and it is said that she is asked.
  expect([souls(), said()]).toEqual([[], ["Looking for that name…"]]);
  expect(button(box, "Show more people")).toBeUndefined();
  await act(async () => waiting.forEach((answer) => answer()));
  await sees(() => expect(souls()).toHaveLength(10));
  expect(said()).toEqual([]);
});

/** Nobody, from Nora, who could not read all of the list. */
const inPart = () => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-01T00:00:00Z", from: { source: "management.subjects", complete: false, failed: ["discovery"] }, scope: null, trace: null, payload: { items: [], order: "anyone,name,id", complete: false, next_cursor: null } }), { headers: { "Content-Type": "application/json" } });
const missing = "Part of this list can't be read right now, so somebody may be missing from it.";
const notes = () => [...box.querySelectorAll(".blk > .note:not(.bad)")].map((p) => p.textContent);

test("a name that is not found is not said to be nobody's where part of the list could not be read", async () => {
  await real({ people: alone, statements: only({ "room-flat": crowd(120) }) }, (_, body) => (body.includes("nobody") ? inPart() : null));
  expect(notes()).toEqual([]);
  await find("nobody");
  await sees(() => expect(notes()).toEqual([missing]));
  expect([souls(), said()]).toEqual([[], []]);
});

test("where part of the list could not be read, nobody known from elsewhere is drawn as having nothing more", async () => {
  let part = false;
  const { client } = await real({ people: alone, places: under, statements: only({ [WORK.id]: [says("Somebody", "delegate")] }) }, (url) => (part && url.pathname === "/v1/management/subjects" && !url.searchParams.has("action") ? inPart() : null));
  expect([souls(), notes()]).toEqual([["Somebody"], []]);
  part = true;
  await act(async () => client.invalidateQueries());
  await sees(() => expect(notes()).toEqual([missing]));
  expect(souls()).toEqual([]);
});

test("a name that could not be asked for is not said to be nobody's", async () => {
  await real({ people: alone, statements: only({ "room-flat": crowd(120) }) }, (_, body) => (body ? new Response("", { status: 503 }) : null));
  await find("Person 11");
  await sees(() => expect(box.querySelector(".blk .note.bad")).not.toBeNull());
  expect(said()).toEqual([]);
});

test("that no more of those with a name can be read is said once, where the button is", async () => {
  await real({ people: alone, statements: only({ "room-flat": crowd(120) }) }, (_, body) => (body.includes('"cursor":"') ? new Response("", { status: 503 }) : null));
  await find("person");
  await sees(() => expect(said()).toEqual([]));
  await press(button(box, "Show more people"));
  await sees(() => expect(box.querySelectorAll(".blk .note.bad")).toHaveLength(1));
  expect(button(box, "Show more people")!.previousElementSibling!.className).toBe("note bad");
});

test("where it cannot be read who looks after the unit, that is said", async () => {
  await real({}, (url) => (url.searchParams.has("action") ? new Response("", { status: 503 }) : null));
  await sees(() => expect(box.querySelector(".top .note.bad span")!.textContent).toBe("Who looks after it can't be read right now."));
  expect(box.querySelector(".top")!.textContent).not.toContain("Looked after by");
  expect(knots("Lin")[1]).toBe("talk");
});

test("whoever may only add people sees who is there and by which accounts, and nobody is said to have nothing", async () => {
  await real({ places: (all) => all.map((p) => ({ ...p, actions: ["manage_members"] })) });
  expect(box.querySelector(".blk .note")!.textContent).toContain("shown only to those who decide it");
  expect(souls()).toContain("Theo");
  expect(box.querySelectorAll(".soul td, .soul.any")).toHaveLength(0);
  expect(box.textContent).not.toContain("Nothing yet");
  await press(row("Theo").querySelector("button"));
  expect([...box.querySelectorAll(".accounts li")].map((li) => li.textContent)).toEqual(["theo_k", "Theo K.", "ends in 4127"]);
  // What changed is not theirs to read either.
  expect(box.querySelector(".person1")!.textContent).not.toContain("What changed");
});

test("a unit without a name is spoken of all the same", async () => {
  await open("people", { places: (all) => all.map((p) => (p.kind === "unit" ? { ...p, name: null } : p)) });
  await press(row("Theo").querySelector("button"));
  expect(box.querySelector(".where")!.textContent).toContain("All of this place");
  expect(box.querySelector(".person1")!.textContent).toContain("Looks after this place");
});

test("where the place to go on from is gone, that is said, and the next try begins again and goes on", async () => {
  // The last one of the first page holds nothing any more once the next page is asked for.
  let all = crowd(60);
  const { asked } = await real({ people: alone, statements: (_, at) => (at === "room-flat" ? all : []) });
  all = all.filter((s) => s.subject !== "anyone" && s.subject.id !== "person-person 049");
  asked.length = 0;
  await press(button(box, "Show more people"));
  // Said where the button is, for the top of the list is far away by then.
  await sees(() => expect(button(box, "Show more people")!.previousElementSibling!.className).toBe("note bad"));
  expect(box.querySelectorAll(".blk .note.bad")).toHaveLength(1);
  // Refused, it would be refused again.
  expect(asked.filter((url) => url.includes("cursor"))).toHaveLength(1);
  expect(souls()).toHaveLength(50);
  await press(button(box, "Show more people"));
  await sees(() => expect(souls()).toHaveLength(59));
  expect(box.querySelector(".blk .note.bad")).toBeNull();
});

test("nobody is drawn before what stands around the unit is read, for they may be denied there", async () => {
  let down = true;
  const { client } = await real({ places: under, statements: only({ "place-work": both("Lin", { effect: "deny" }), "room-flat": both("Lin") }) }, (url) => (url.searchParams.get("resource") === "place-work" && down ? new Response("", { status: 503 }) : null), ".note.bad");
  expect(box.querySelector(".reach")).toBeNull();
  down = false;
  await act(async () => void client.invalidateQueries());
  await sees(() => expect(knots("Lin", "data-over")).toEqual(Array(6).fill("shut")));
  expect(box.querySelector(".note.bad")).toBeNull();
});

test("somebody is drawn only when what stands for them is read too", async () => {
  let answer = () => {};
  await real({ statements: only({ "room-flat": [...crowd(60), ...both("Tobias"), { ...says("x", "speak"), subject: "anyone" }] }) }, (url) => (url.pathname.endsWith("/subjects") && url.searchParams.has("cursor") ? new Promise((done) => { answer = () => done(null); }) : null));
  expect(souls()).toHaveLength(50);
  expect(row("Jonas").textContent).toContain("Nothing yet");
  await press(button(box, "Show more people"));
  // Anyone is one of the first fifty who hold something, so it is known as far as the forty-ninth.
  await sees(() => expect(souls().at(-1)).toBe("Person 048"));
  expect(souls()).not.toContain("Theo");
  await act(async () => answer());
  await sees(() => expect(souls()).toContain("Tobias"));
  expect(knots("Tobias")[1]).toBe("talk");
  expect(row("Theo").textContent).toContain("Nothing yet");
});

test("somebody shut out of a room who is let look there still may not talk, though they may in the rest of the server", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  await make(button(at("#general"), "Look"));
  await sees(() => expect(knots("Tobias")[2]).toBe("look"));
  expect(ops(manage).map((op) => [op.kind, op.actions])).toEqual([["allow", ["view"]], ["retract_deny", ["view"]]]);
  expect(at("#general").textContent).toContain("Look, Shut out of talking only");
  expect(knots("Tobias", "data-partly")).toEqual([null, null, "true", null, null, null]);
});

test("the more that was given around a room is what its line shows, and a deny of one thing cuts it", async () => {
  await open("people", { statements: only({ "place-friends": [says("Jonas", "view"), ...both("Lin")], "place-crag": [...both("Jonas"), says("Lin", "speak", { effect: "deny" })], "room-crag-lifts": both("Lin") }) });
  expect(knots("Jonas", "data-over")).toEqual(["look", "look", "talk", "talk", "talk", "look"]);
  expect(knots("Lin", "data-over")).toEqual(["talk", "talk", "look", "look", "look", "talk"]);
  // Drawn over the line that is left, and the knot given beneath it has no full effect.
  expect(line("Lin")).toEqual(["talk", "talk", "look+shut", "look+shut", "look+shut", "talk"]);
  expect(knots("Lin", "data-beneath")).toEqual([null, null, null, null, "true", null]);
  expect(row("Lin").querySelectorAll("td")[4]!.textContent).toBe("Talk, Shut out of talking only in all of Crag club, Talk in all of Friends");
});

test("nobody is said to be let in where all around it is shut, and of what is shut only in part the rest is said", async () => {
  await open("people", { statements: only({ "place-friends": both("Jonas", { effect: "deny" }), "room-flat": [...both("Jonas"), ...both("Lin")], "place-crag": [says("Lin", "speak", { effect: "deny" })], "room-crag-lifts": both("Lin") }) });
  const told = async (name: string) => { await press(row(name).querySelector("button")); return [...box.querySelectorAll(".sum p")].map((p) => p.textContent); };
  expect(await told("Jonas")).toEqual(["Given in Flat 12, but shut out of everything around.", "Shut out of all of Friends."]);
  expect(await told("Lin")).toEqual(["Is in Flat 12, and may talk and look there.", "Shut out of talking in all of Crag club.", "Would also be let in to: #lifts in Crag club"]);
});

test("a deny of one of the two is said as that, is not drawn as a shut-out, and the other can still be denied", async () => {
  const { manage } = await open("people", { statements: only({ "room-flat": [says("Jonas", "speak", { effect: "deny" })], "room-kyoto": both("Jonas", { effect: "deny" }) }) });
  expect(knots("Jonas")).toEqual(["none", "mute", "none", "none", "none", "shut"]);
  expect([...row("Jonas").querySelectorAll("td > i")].map((i) => i.querySelector("svg")?.classList.contains("lucide-x") ?? null)).toEqual([null, false, null, null, null, true]);
  await press(row("Jonas").querySelector("button"));
  expect(at("Flat 12").textContent).toContain("Shut out of talking only");
  expect(chosen("Flat 12")).toBeUndefined();
  await make(button(at("Flat 12"), "Shut out"));
  expect(ops(manage)[0]).toMatchObject({ kind: "deny", actions: ["view"] });
});

test("what a list holds and is denied already is said to stay, and only what would be denied is asked about", async () => {
  const held: Partial<StatementItem> = { sources: [{ kind: "member_list", resource: null }] };
  const { manage } = await open("people", { statements: only({ "room-flat": both("Lin", held), "room-kyoto": [...both("Lin", held), ...both("Lin", { effect: "deny" })] }) });
  await press(row("Lin").querySelector("button"));
  await press(button(at("Kyoto in March"), "Not set"));
  expect(at("Kyoto in March").querySelector("[role=alert]")!.textContent).toContain("They stay shut out here");
  expect(at("Kyoto in March").querySelector(".b.bad")).toBeNull();
  await press(button(at("Flat 12"), "Look"));
  expect(at("Flat 12").querySelector("[role=alert]")!.textContent).toContain("Block talking here instead?");
  expect(manage).not.toHaveBeenCalled();
  await press(button(at("Flat 12"), "Block it"));
  expect(ops(manage)[0]).toMatchObject({ kind: "deny", actions: ["speak"] });
});

test("what stands on the workspace counts for the unit, and is not changed from here", async () => {
  await open("people", { places: under, statements: only({ "place-work": [says("Theo", "manage_grants"), says("Theo", "direct", { effect: "deny" })], "place-friends": [says("Theo", "direct")] }) });
  await sees(() => expect(box.textContent).toContain("Looked after by Theo"));
  expect(row("Theo").querySelector("b .i")).not.toBeNull();
  await press(row("Theo").querySelector("button"));
  const kept = [...box.querySelectorAll(".kept")].map((k) => k.textContent!);
  expect(kept[0]).toMatch(/^Private messages with Nora.*No in all of HomeNo$/);
  expect(kept[2]).toMatch(/^Decide who may do what.*Yes in all of HomeYes$/);
});

test("who looks after a server alone is said in the unit it is in, and can be taken back there", async () => {
  const { manage } = await open("people", { statements: only({ "place-crag": [says("Jonas", "manage_grants")] }) });
  expect(row("Jonas").querySelector("b .i")).toBeNull();
  await press(row("Jonas").querySelector("button"));
  const there = [...box.querySelectorAll(".kept")].at(-1)!;
  expect(there.textContent).toContain("Decide who may do whatAll of Crag clubGiven here");
  await make(there.querySelector("[role=switch]"));
  expect(ops(manage)[0]).toEqual({ kind: "retract_allow", subject: "person-jonas", actions: ["manage_grants"], place: "place-crag" });
});

test("a management action is given only after it was said what it means, and one's own is given up only so", async () => {
  const { manage } = await open();
  const toggle = (action: string) => box.querySelector(`[role=switch][aria-labelledby^=k-${action}]`);
  await press(row("Mei").querySelector("button"));
  await press(toggle("delegate"));
  expect(box.querySelector(".person1 [role=alert]")!.textContent).toContain("Mei will choose who looks after Friends");
  await press(button(box, "Leave it"));
  await press(row("You").querySelector("button"));
  await press(toggle("delegate"));
  expect(box.querySelector(".person1 [role=alert]")!.textContent).toContain("This is your own, for Friends");
  expect(manage).not.toHaveBeenCalled();
  await press(button(box, "Give it up"));
  await sees(() => expect(ops(manage)[0]).toMatchObject({ kind: "retract_allow", actions: ["delegate"] }));
});

test("before somebody looks after anything for the first time it is asked which of what they sign in with is theirs, and only that is sent", async () => {
  const { manage } = await open(), asks = () => box.querySelector(".person1 [role=alert]");
  await press(row("Mei").querySelector("button"));
  await press(box.querySelector("[role=switch][aria-labelledby^=k-manage_members]"));
  await press(button(box, "Give it"));
  await sees(() => expect(asks()!.textContent).toContain("Ask Mei which of these they set up themselves."));
  const ticks = () => [...asks()!.querySelectorAll<HTMLInputElement>("input")];
  expect([ticks().map((i) => i.checked), button(box, "Give it")!.disabled, box.querySelector(".person1 .danger")]).toEqual([[false, false], true, null]);
  await press(ticks()[0]);
  await press(button(box, "Give it"));
  await sees(() => expect(asks()).toBeNull());
  expect(manage.mock.calls.map(([op]) => (op as { their_proofs: string[] | null }).their_proofs)).toEqual([null, ["passkey:theirs"]]);
  await sees(() => expect(box.querySelector("[role=switch][aria-labelledby^=k-manage_members]")!.getAttribute("aria-checked")).toBe("true"));
});

test("arrows move along the choices and change nothing, and the place is not lost once a question is answered", async () => {
  const { manage } = await open();
  await press(row("Jonas").querySelector("button"));
  // Tab comes to what is chosen and to nothing else of the group.
  expect([...at("#lifts").querySelectorAll<HTMLElement>("[aria-pressed]")].map((b) => b.tabIndex)).toEqual([-1, -1, 0, -1]);
  // In a room nothing is asked first, so a choice made on the way would be done at once.
  let where = "#topos";
  const all = () => [...at(where).querySelectorAll<HTMLElement>("[aria-pressed]")];
  const key = (k: string) => act(async () => { document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true })); });
  await act(async () => all()[0]!.focus());
  await key("ArrowLeft");
  expect(document.activeElement).toBe(all()[3]);
  await key("ArrowRight");
  expect(document.activeElement).toBe(all()[0]);
  await key("End");
  expect(manage).not.toHaveBeenCalled();
  // Whoever leaves and comes back is on what is chosen again, and not where the arrows left off.
  expect([document.activeElement === all()[3], ...all().map((b) => b.tabIndex)]).toEqual([true, 0, -1, -1, -1]);
  where = "All of Friends";
  await act(async () => all()[3]!.focus());
  await press(all()[3]);
  expect(manage).not.toHaveBeenCalled();
  await act(async () => button(at("All of Friends"), "Shut them out")!.focus());
  await press(button(at("All of Friends"), "Shut them out"));
  expect(document.activeElement).toBe(all()[3]);
});

test("what is not in force yet is marked wherever it reaches, and said", async () => {
  await open("people", { statements: only({ "place-friends": [...both("Jonas", { effect: "deny", in_force: false }), says("Jonas", "direct", { in_force: false })], "room-flat": both("Lin", { in_force: false }) }) });
  expect([...row("Jonas").querySelectorAll(".run path")].every((path) => path.hasAttribute("data-pending"))).toBe(true);
  expect(row("Jonas").querySelector("td")!.textContent).toBe("Shut out in all of Friends, Not in force yet");
  expect(knots("Lin", "data-pending")).toEqual([null, "true", null, null, null, null]);
  expect(box.querySelector(".manage-legend")!.textContent).toContain("Not in force yet");
  await press(row("Jonas").querySelector("button"));
  expect(box.querySelector(".kept")!.textContent).toContain("Not in force yet");
});

test("where only one of the two waits in a room, it is not said of the whole of it", async () => {
  await open("people", { statements: only({ "room-flat": [says("Lin", "view"), says("Lin", "speak", { in_force: false })] }) });
  expect(row("Lin").querySelector("td[data-pending]")!.textContent).toContain("Talking not in force yet");
  await press(row("Lin").querySelector("button"));
  expect(box.querySelector(".person1 .sum")!.textContent).toContain("Talking is not in force yet.");
  expect(at("Flat 12").textContent).toContain("Talking not in force yet");
});

test("the heading over the words for a room says no more than the words do", async () => {
  await real({ places: (all) => all.map((p) => ({ ...p, actions: ["manage_grants"] })), statements: only({ "place-crag": both("Jonas") }), people: (all) => all.map((p) => (p.id === "person-you" ? { ...p, ready: false } : p)) });
  expect([box.querySelector(".another h2")!.textContent, [...box.querySelectorAll(".tell > [lang=en]")].map((l) => l.textContent)]).toEqual(["Add or remove somebody", ["!!!member add @name", "!!!member remove @name"]]);
});

test("another unit has its own people, and takes nothing along that was begun in the first", async () => {
  const other: Place = { ...WORK, id: "place-other", kind: "unit", name: "Work", actions: ["delegate", "manage_grants", "manage_members"] };
  const { manage } = await open("people", { places: (all) => [...all, other], people: (all, within) => all.filter((m) => within !== "place-other" || ["Ines", "Lin"].includes(m.name!)) });
  await press(row("You").querySelector("button"));
  await press(box.querySelector("[role=switch][aria-labelledby^=k-delegate]"));
  expect(button(box, "Give it up")).toBeDefined();
  // Tab comes to the one that is looked at, wherever the arrows were.
  await act(async () => button(box, "Work")!.focus());
  expect(["Friends", "Work"].map((name) => button(box, name)!.tabIndex)).toEqual([0, -1]);
  await press(button(box, "Work"));
  await sees(() => expect([...box.querySelectorAll(".soul b")].map((b) => b.textContent)).toEqual(["You", "Lin"]));
  expect([button(box, "Give it up"), box.querySelector(".person1")]).toEqual([undefined, null]);
  expect(manage).not.toHaveBeenCalled();
});

test("a suspended person is said to be, and nothing of theirs is changed meanwhile", async () => {
  await open("people", { people: (all) => all.map((m) => ({ ...m, suspended: m.name === "Jonas" })) });
  expect(row("Jonas").textContent).toContain("Suspended");
  await press(row("Jonas").querySelector("button"));
  expect(box.querySelectorAll(".person1 [aria-pressed], .person1 [role=switch]")).toHaveLength(0);
});

test("whoever looks after a server alone is not told to register a room to it", async () => {
  await open("rooms", { places: (all) => all.filter((p) => p.id === "place-crag" || p.parent === "place-crag").map((p) => (p.id === "place-crag" ? { ...p, parent: null } : p)) });
  expect(box.querySelector("h1")!.textContent).toBe("Crag club");
  expect(box.textContent).toContain("Named in the settings file");
  expect(box.textContent).not.toContain("!!!");
});

test("whoever manages a workspace that has no unit in it is told that there is nothing here", async () => {
  await open("people", { places: () => [WORK], until: ".nothing" });
  expect(box.textContent).toContain("You look after nothing here");
});

test("a server whose rooms cannot be listed says so, over the people and among the rooms", async () => {
  const { standing } = await open();
  expect(box.querySelector(".note.bad")).toBeNull();
  const places = standing.places().map((p) => (p.kind === "space" ? { ...p, listing: "unavailable" as const } : p));
  vi.spyOn(standing, "places").mockReturnValue(places);
  for (const view of ["people", "rooms"] as const) {
    await act(async () => root!.unmount());
    await open(view);
    expect(box.textContent).toContain(view === "people" ? "Some rooms of Crag club may be missing here" : "Its rooms can't be listed right now");
  }
});

test("where another place's member list holds it, that place is named", async () => {
  await open("people", { statements: (all) => all.map((s) => ({ ...s, sources: [{ kind: "member_list", resource: "place-crag" }] })) });
  await press(row("Jonas").querySelector("button"));
  expect(at("#lifts").textContent).toContain("From the member list of Crag club");
});

test("whoever cannot prove themselves yet is not given to look after it, and that is said", async () => {
  await open();
  await press(row("Jonas").querySelector("button"));
  const given = () => [...box.querySelectorAll<HTMLButtonElement>("[aria-labelledby^=k-manage], [aria-labelledby^=k-delegate]")];
  expect(given().map((s) => s.disabled)).toEqual([true, true, true]);
  expect(box.querySelector(".person1")!.textContent).toContain("Jonas needs a passkey or an authenticator app first. They add it themselves");
  await press(row("Mei").querySelector("button"));
  expect(given().map((s) => s.disabled)).toEqual([false, false, false]);
});

test("anyone at all can be let in to talk, is never shut out, and is shown a room only by a choice that says so", async () => {
  const { manage } = await open();
  await press(row("Anyone else").querySelector("button"));
  expect([...at("#topos").querySelectorAll("[aria-pressed]")].map((b) => b.textContent)).toEqual(["Not set", "Talk"]);
  expect(chosen("#general")).toBe("Talk");
  // A large server is opened in one go, for whoever is in it.
  await make(button(at("All of Crag club"), "Talk"));
  await sees(() => expect(knots("Anyone else", "data-over")).toEqual(["none", "none", "speak", "speak", "speak", "none"]));
  await sees(() => expect(box.querySelector("[aria-busy=true]")).toBeNull());
  await press(box.querySelector("[role=switch][aria-labelledby='k-view-place-crag']"));
  expect(box.querySelector(".person1 [role=alert]")!.textContent).toContain("Everybody Nora knows will see the pictures, documents and threads of Crag club");
  expect(ops(manage)).toEqual([{ kind: "allow", subject: "anyone", actions: ["speak"], place: "place-crag" }]);
  await press(button(box, "Show it"));
  await sees(() => expect(knots("Anyone else", "data-over")).toEqual(["none", "none", "talk", "talk", "talk", "none"]));
  // No longer let in to talk, they still look until that is ended too.
  await make(button(at("All of Crag club"), "Not set"));
  await sees(() => expect(knots("Anyone else", "data-over")).toEqual(["none", "none", "look", "look", "look", "none"]));
});

test("what anyone may do in a room is said beside what stands for each person", async () => {
  await open("people", { statements: only({ "place-crag": [{ ...says("x", "view"), subject: "anyone" }], "room-crag-general": [{ ...says("x", "speak"), subject: "anyone" }] }) });
  await press(row("Jonas").querySelector("button"));
  expect(at("#general").textContent).toContain("Anyone may talk hereEverybody Nora knows may look here");
  expect(at("#topos").textContent).not.toContain("Anyone may talk here");
  expect(at("#topos").textContent).toContain("Everybody Nora knows may look here");
  expect(at("Flat 12").textContent).not.toContain("may look here");
  await press(row("Anyone else").querySelector("button"));
  expect(at("#general").textContent).not.toContain("Anyone may talk here");
});

test("what anyone may do is not said of somebody it is denied or who is suspended, and is said not to be in force yet", async () => {
  const anyone = (action: Action, more: Partial<StatementItem> = {}): StatementItem => ({ ...says("x", action, more), subject: "anyone" });
  await open("people", {
    people: (all) => all.map((m) => ({ ...m, suspended: m.name === "Lin" })),
    statements: only({ "place-friends": [anyone("speak")], "room-flat": [anyone("view", { in_force: false })], "room-kyoto": both("Jonas", { effect: "deny" }) }),
  });
  await press(row("Jonas").querySelector("button"));
  expect(at("Kyoto in March").textContent).not.toContain("Anyone may talk here");
  expect(at("Flat 12").textContent).toContain("Anyone may talk hereEverybody Nora knows may look here, Not in force yet");
  await press(row("Lin").querySelector("button"));
  expect(box.querySelector(".where")!.textContent).not.toContain("Anyone may");
});

test("what everybody may look at is ended there too, said of a wider place, and changed only by whoever may", async () => {
  const anyone: StatementItem = { ...says("x", "view"), subject: "anyone" }, shown = (place: string) => box.querySelector(`#k-view-${place}`)!.closest(".kept")!;
  const { manage } = await open("people", { statements: only({ "place-crag": [anyone], "room-flat": [anyone] }), places: (all) => all.map((p) => (p.id === "room-kyoto" ? { ...p, actions: ["delegate"] } : p.id === "room-crag-topos" ? { ...p, actions: ["manage_members"] } : p)) });
  await press(row("Anyone else").querySelector("button"));
  expect(shown("room-crag-lifts").textContent).toContain("Yes in all of Crag clubYes");
  expect([shown("room-crag-lifts"), shown("room-kyoto")].map((k) => k.querySelector("[role=switch]"))).toEqual([null, null]);
  expect(box.querySelector("#k-view-room-crag-topos")).toBeNull();
  await make(shown("room-flat").querySelector("[role=switch]"));
  expect(ops(manage)).toEqual([{ kind: "retract_allow", subject: "anyone", actions: ["view"], place: "room-flat" }]);
});

test("what stands on the unit itself can be taken back though the workspace gives it too, and keeps its place while that is done", async () => {
  const { manage } = await open("people", { places: under, statements: only({ "place-work": [says("Theo", "manage_grants")], "place-friends": [says("Theo", "manage_grants")] }) });
  await press(row("Theo").querySelector("button"));
  const toggle = box.querySelector<HTMLButtonElement>("[role=switch][aria-labelledby^=k-manage_grants]")!;
  await act(async () => toggle.focus());
  await make(toggle);
  expect(ops(manage)[0]).toMatchObject({ kind: "retract_allow", actions: ["manage_grants"], place: "place-friends" });
  expect([toggle.disabled, document.activeElement === toggle]).toEqual([false, true]);
});

test("those a statement names are there though nobody can say who else is", async () => {
  await open("people", { people: () => null });
  await sees(() => expect(box.querySelector(".note.bad")).not.toBeNull());
  expect(knots("Ravi")[0]).toBe("talk");
  expect(box.textContent).toContain("Only people who were given something are listed here");
});

test("somebody Nora gives no name for is there all the same", async () => {
  await open("people", { people: () => null, statements: only({ "room-flat": both("Lin").map((s) => ({ ...s, subject: { id: "person-x", name: null } })) }) });
  expect(knots("Somebody")[1]).toBe("talk");
});

test("a room that is gone is no column, and is said to be gone among the rooms", async () => {
  await open();
  expect(box.querySelector("thead")!.textContent).not.toContain("#summer-trip");
  await act(async () => root!.unmount());
  await open("people", { statements: only({ "room-crag-summer-trip": both("Jonas"), "room-flat": both("Lin") }) });
  expect(row("Jonas").textContent).toContain("Nothing yet");
  await act(async () => root!.unmount());
  vi.restoreAllMocks();
  await open("rooms");
  const gone = [...box.querySelectorAll(".room")].find((r) => r.querySelector("b")?.textContent === "#summer-trip")!;
  expect(gone.textContent).toContain("No longer there");
  expect(box.querySelector(".room")!.textContent).toContain("Signal, takes in everything said");
});

test("the row that was pressed stays where it was, though another above it closes", async () => {
  await open();
  await press(row("You").querySelector("button"));
  // An opened person takes much room, and only those above a row push it down.
  vi.spyOn(row("Mei"), "getBoundingClientRect").mockImplementation(() => ({ top: (row("Mei").compareDocumentPosition(box.querySelector(".person1")!) & Node.DOCUMENT_POSITION_PRECEDING ? 1_400 : 400) - box.querySelector(".reachw")!.scrollTop }) as DOMRect);
  const by = vi.fn();
  vi.stubGlobal("scrollBy", by);
  let to = 1_000;
  // The board itself can go back so far and no further.
  Object.defineProperty(box.querySelector(".reachw"), "scrollTop", { get: () => to, set: (v: number) => { to = Math.max(0, Math.min(1_000, v)); } });
  await press(row("Mei").querySelector("button"));
  expect(to).toBe(0);
  to = 300;
  await press(row("You").querySelector("button"));
  await press(row("Mei").querySelector("button"));
  expect(by.mock.calls.map(([o]) => o.top)).toEqual([-700]);
});

test("the commands to let somebody in are those Nora knows, in every language, and only what one may do oneself", async () => {
  const { setLanguage } = await import("../i18n");
  setLanguage("zh-Hant-HK");
  const lines = () => [...box.querySelectorAll(".tell > [lang=en]")].map((l) => l.textContent);
  await open();
  expect(lines()).toEqual(["!!!member register @name", "!!!member add @name"]);
  await act(async () => root!.unmount());
  await open("people", { places: (all) => all.map((p) => ({ ...p, actions: ["manage_members"] })) });
  expect(lines()).toEqual(["!!!member register @name"]);
  await act(async () => root!.unmount());
  await open("rooms");
  expect(box.textContent).not.toContain("!!!");
});

test("why Nora refused is said, and what stands is read again after every answer", async () => {
  let given = false;
  const { manage } = await open("people", { statements: (all, place) => (given && place === "room-flat" ? both("Jonas", { effect: "deny" }) : all) });
  await press(row("Jonas").querySelector("button"));
  manage.mockImplementationOnce(async () => { given = true; return { outcome: "rejected", reason: "stale_revision", revision: "other" }; });
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(at("Flat 12").querySelector("[role=alert]")?.textContent).toBe("Somebody else changed this a moment ago. This is what stands now."));
  expect(knots("Jonas")[1]).toBe("shut");
  manage.mockImplementationOnce(async () => ({ outcome: "rejected", reason: "last_administrator" }));
  await make(button(at("#lifts"), "Not set"));
  await sees(() => expect(at("#lifts").querySelector("[role=alert]")?.textContent).toContain("Nobody else can choose who looks after it"));
});

test("what Nora has begun and finishes by herself is not asked for again", async () => {
  const { manage } = await open();
  await press(row("Jonas").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "incomplete" }));
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(at("Flat 12").querySelector("[role=alert]")?.textContent).toContain("finishes it by herself"));
  // She would not take another change there meanwhile, so none is offered.
  expect([at("Flat 12"), at("#lifts")].map((place) => !!place.querySelector("[data-slot=toggle-group]"))).toEqual([false, true]);
});

test("where Nora finishes a step by herself and the rest was not sent, that is said", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "incomplete" }));
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(at("#general").querySelector("[role=alert]")?.textContent).toContain("The rest was not sent."));
  expect(manage).toHaveBeenCalledTimes(1);
});

/** What is said of a change before it is done. */
const will = (place: string) => [...at(place).querySelectorAll(".will li")].map((li) => li.textContent);

test("before anything is sent it is said who gets or loses what and where, also what goes along with it", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  await press(button(at("#general"), "Talk"));
  expect(will("#general")).toEqual(["Give Tobias: Talk, Look · #general in Crag club", "No longer shut Tobias out of: Talk, Look · #general in Crag club"]);
  await press(button(at("All of Crag club"), "Look"));
  expect(will("All of Crag club")).toEqual(["Take back from Tobias: Talk · All of Crag club"]);
  await press(button(at("All of Friends"), "Shut out"));
  expect(will("All of Friends")).toEqual(["Shut Tobias out of: Talk, Look, Private messages with Nora · All of Friends"]);
  await press(button(box, "Leave it"));
  expect(box.querySelector(".will")).toBeNull();
  expect(manage).not.toHaveBeenCalled();
});

test("what is asked is brought into sight, and leaving it leaves the page standing", async () => {
  // A browser may answer a scroll with a promise, which is nothing to be done when the question goes.
  const scrolled = vi.fn(() => Promise.resolve());
  Element.prototype.scrollIntoView = scrolled as never;
  try {
    await open();
    await press(row("Jonas").querySelector("button"));
    await press(button(at("Flat 12"), "Talk"));
    expect(scrolled).toHaveBeenCalledWith(expect.objectContaining({ block: "nearest" }));
    await press(button(box, "Leave it"));
    expect(row("Jonas")).toBeDefined();
  } finally { delete (Element.prototype as Partial<Element>).scrollIntoView; }
});

test("what one saw goes with a change, and each step names what the one before left", async () => {
  const { manage } = await open(), { statementList } = await import("../api/sample/manage");
  const seen = statementList("room-crag-general").payload!.items.find((s) => s.subject !== "anyone")!.revision;
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: "after the first" }));
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(manage).toHaveBeenCalledTimes(2));
  expect(manage.mock.calls.map(([op]) => op.revision)).toEqual([seen, "after the first"]);
  await press(row("Jonas").querySelector("button"));
  await make(button(at("Flat 12"), "Look"));
  await sees(() => expect(manage).toHaveBeenCalledTimes(3));
  expect(manage.mock.calls[2]![0].revision).toBe("nothing");
});

test("a step is never taken blindly: where Nora did not name what stands now, it stops and says that part was done", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: null }));
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(at("#general").querySelector("[role=alert]")?.textContent).toContain("Only part of this was done"));
  expect(manage).toHaveBeenCalledTimes(1);
});

test("what somebody else changed while it was being decided is not written over: it is shown, and has to be chosen anew", async () => {
  const { access, manage } = await open();
  await press(row("Jonas").querySelector("button"));
  await press(button(at("Flat 12"), "Talk"));
  await act(async () => void (await access.change({ id: "theirs", kind: "grant", their_proofs: null, effect: "deny", subject: "person-jonas", actions: ["speak", "view"], resource: "room-flat", revision: "nothing" })));
  await sees(() => expect(knots("Jonas")[1]).toBe("shut"));
  await press(button(at("Flat 12"), "Change it"));
  await sees(() => expect(at("Flat 12").querySelector("[role=alert]")?.textContent).toContain("Somebody else changed this a moment ago"));
  expect([knots("Jonas")[1], chosen("Flat 12"), at("Flat 12").querySelector(".will")]).toEqual(["shut", "Shut out", null]);
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(knots("Jonas")[1]).toBe("talk"));
  expect(new Set(manage.mock.calls.map(([op]) => op.id)).size).toBe(manage.mock.calls.length);
});

test("refused half way, both are said: that part was done, and why the rest was not", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", revision: "next" })).mockImplementationOnce(async () => ({ outcome: "rejected", reason: "stale_revision" }));
  await make(button(at("#general"), "Talk"));
  await sees(() => expect(at("#general").textContent).toContain("Part of this was done, and the rest was not."));
  expect(at("#general").textContent).toContain("Somebody else changed this a moment ago");
});

test("one's own last right is given up only once that was said as well", async () => {
  const { manage } = await open();
  await press(row("You").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "rejected", reason: "own_last_management_action" }));
  await press(box.querySelector("[role=switch][aria-labelledby^=k-manage_members]"));
  await press(button(box, "Give it up"));
  await sees(() => expect(box.querySelector(".person1 [role=alert]")?.textContent).toContain("This is the last thing you look after in Friends"));
  expect(manage.mock.calls.map(([op]) => op.kind === "retract" && op.confirmed)).toEqual([false]);
  await press(button(box, "Give up the last one"));
  await sees(() => expect(manage).toHaveBeenCalledTimes(2));
  expect(manage.mock.calls[1]![0]).toMatchObject({ kind: "retract", actions: ["manage_members"], confirmed: true });
  expect(manage.mock.calls[1]![0].id).not.toBe(manage.mock.calls[0]![0].id);
});

test("what is refused is said where the keyboard is, and leaving the second question gives it back to the switch", async () => {
  const { manage } = await open();
  await press(row("You").querySelector("button"));
  const lever = box.querySelector<HTMLElement>("[role=switch][aria-labelledby^=k-manage_members]")!;
  // As with a mouse, the press leaves the keyboard where it was.
  const giveUp = async () => { await act(async () => row("You").querySelector("button")!.focus()); await press(lever); await act(async () => button(box, "Give it up")!.focus()); await press(button(box, "Give it up")); };
  manage.mockImplementationOnce(async () => ({ outcome: "rejected", reason: "last_administrator" }));
  await giveUp();
  await sees(() => expect(box.querySelector(".person1 .danger")?.textContent).toContain("Nobody else can choose"));
  expect(document.activeElement).toBe(lever);
  manage.mockImplementationOnce(async () => ({ outcome: "rejected", reason: "own_last_management_action" }));
  await giveUp();
  await sees(() => expect(button(box, "Give up the last one")).toBeDefined());
  expect(document.activeElement).toBe(button(box, "Leave it"));
  await press(button(box, "Leave it"));
  expect(document.activeElement).toBe(lever);
});

test("where Nora finishes it by herself the control goes, and the keyboard is on what was said of it", async () => {
  const { manage } = await open();
  await press(row("Jonas").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "incomplete" }));
  await act(async () => button(at("Flat 12"), "Talk")!.focus());
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(at("Flat 12").textContent).toContain("finishes it by herself"));
  expect(document.activeElement).toBe(at("Flat 12").querySelector("[role=alert]")!.parentElement);
});

test("a change in one of two rooms of the same name says in which server it is", async () => {
  await open("people", { places: (all) => all.map((p) => (p.id === "room-flat" ? { ...p, name: "#lifts" } : p)) });
  await press(row("Jonas").querySelector("button"));
  await press([...box.querySelectorAll(".where > li")].filter((li) => li.querySelector("b")!.textContent === "#lifts").map((li) => button(li, "Look")).at(-1));
  expect(box.querySelector(".will")!.textContent).toBe("Take back from Jonas: Talk · #lifts in Crag club");
});

test("somebody who looks after something already is not told to add their first passkey themselves", async () => {
  await open("people", { statements: only({ "place-crag": [says("Jonas", "manage_grants")] }), people: (all) => all });
  await press(row("Jonas").querySelector("button"));
  expect(box.querySelector(".person1")!.textContent).toContain("whoever runs this Nora has to set up the first one with them");
});

test("in a row only what has effect is counted", async () => {
  await open("people", { statements: only({ "place-crag": both("Jonas", { effect: "deny" }), "room-crag-lifts": both("Jonas"), "room-flat": both("Jonas"), "room-kyoto": both("Lin", { in_force: false }) }) });
  expect(row("Jonas").querySelector(".small")!.textContent).toBe("Shut out of Crag club");
  expect(row("Lin").querySelector(".small")!.textContent).toBe("Not in force yet");
});

test("that it could not be told whether something still allows it is said after a taking back, and after nothing else", async () => {
  const twice: Partial<StatementItem> = { sources: [{ kind: "member_list", resource: "room-flat" }, { kind: "authored", resource: null }] }, untold = "couldn't be told";
  const { manage } = await open("people", { statements: only({ "room-flat": both("Lin", twice), "room-crag-lifts": both("Jonas") }) });
  manage.mockImplementation(async () => ({ outcome: "complete", still: null, revision: "next" }));
  await press(row("Jonas").querySelector("button"));
  await make(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[aria-busy=true]")).toBeNull());
  expect(box.textContent).not.toContain(untold);
  await make(button(at("#lifts"), "Not set"));
  await sees(() => expect(at("#lifts").textContent).toContain(untold));
  // After a deny it is certain that nothing does.
  await press(row("Lin").querySelector("button"));
  await press(button(at("Flat 12"), "Not set"));
  await press(button(at("Flat 12"), "Shut them out"));
  await sees(() => expect(ops(manage).at(-1)!.kind).toBe("retract_allow"));
  await sees(() => expect(box.querySelector("[aria-busy=true]")).toBeNull());
  expect(box.textContent).not.toContain(untold);
});

test("what is not in force yet is asked for again until it is, and what was given in a room that is gone is not", async () => {
  const every = setInterval;
  vi.stubGlobal("setInterval", (does: () => void, ms: number) => every(does, ms / 40));
  let settled = false;
  const { asked } = await real({ statements: (_, place) => (place === "room-flat" ? both("Lin", { in_force: settled }) : place === "room-crag-summer-trip" ? both("Jonas", { in_force: false }) : []) });
  expect(knots("Lin", "data-pending")[1]).toBe("true");
  settled = true;
  await sees(() => expect(knots("Lin", "data-pending")[1]).toBeNull());
  asked.length = 0;
  await act(async () => { await new Promise((done) => every(done, 400)); });
  expect(asked).toEqual([]);
});

test("nobody is offered to give themselves a management action, not even one they gave up", async () => {
  await open("people", { statements: only({ "place-friends": [says("You", "manage_grants")] }) });
  await press(row("You").querySelector("button"));
  const kept = (action: string) => box.querySelector(`[id=k-${action}-place-friends]`)!.closest(".kept")!;
  expect(kept("manage_grants").querySelector("[role=switch]")).not.toBeNull();
  expect(kept("delegate").querySelector("[role=switch]")).toBeNull();
  expect(kept("delegate").textContent).toContain("Somebody else has to give it to you.");
});

test("what is about oneself is said to oneself", async () => {
  await open();
  await press(row("You").querySelector("button"));
  expect(box.querySelector(".person1")!.textContent).toContain("In the portal they are shown to you alone.");
  await press(button(at("All of Friends"), "Shut out"));
  expect(at("All of Friends").textContent).toContain("This is about you. Nora stops answering you in all of Friends");
  expect(button(at("All of Friends"), "Shut yourself out")).toBeDefined();
});

test("whoever has no proof strong enough for a change is told so once and given no control, and a place reached from around it is not said to have nothing", async () => {
  await real({ statements: only({ "place-crag": both("Jonas") }), people: (all) => all.map((p) => (p.id === "person-you" ? { ...p, ready: false } : p)) });
  await press(row("Jonas").querySelector("button"));
  expect(box.querySelectorAll(".person1 > .unserved")).toHaveLength(1);
  expect(box.querySelector(".person1 > .unserved")!.textContent).toContain("until you have a passkey or an authenticator app. Whoever runs this Nora has to set up the first one");
  expect(box.querySelectorAll(".person1 :is([data-slot=toggle-group], [role=switch])")).toHaveLength(0);
  expect(box.querySelector(".person1 > .unserved")!.textContent).not.toContain("!!!");
  // The words that do it stand once on the page, that which takes it back among them.
  expect([...box.querySelectorAll(".tell > [lang=en]")].map((l) => l.textContent)).toEqual(["!!!member register @name", "!!!member add @name", "!!!member remove @name"]);
  expect(["#lifts", "Flat 12"].map((place) => at(place).querySelector(".st")!.textContent)).toEqual(["Not set here", "Nothing given"]);
});

test("rooms of the same name in two servers are told apart", async () => {
  const other: Place = { ...WORK, id: "place-board", kind: "space", name: "Board games", parent: "place-friends", platform: "discord" };
  await open("people", { places: (all) => [...all, other, { ...all.find((p) => p.id === "room-crag-general")!, id: "room-board", parent: other.id }], statements: only({ "room-board": both("Jonas") }) });
  expect(row("Jonas").textContent).toContain("Let in, not known if there");
  expect([...box.querySelectorAll("thead tr:last-child th[title]")].map((th) => th.getAttribute("title")).filter((name) => name!.startsWith("#general"))).toEqual(["#general in Crag club", "#general in Board games"]);
});

test("more units than fit beside each other are chosen from a list", async () => {
  const more = ["Family", "Work"].map((name): Place => ({ ...WORK, id: `place-${name}`, kind: "unit", name }));
  await open("people", { places: (all) => [...all, ...more] });
  // The list is loaded by itself, and React draws it only between two looks.
  await vi.waitFor(async () => { await act(async () => {}); expect(box.querySelector(".top [role=combobox] [data-slot=select-value]")!.textContent).toBe("Friends"); }, 5_000);
  await press(box.querySelector(".top [role=combobox]")!);
  // The open list is put at the end of the body.
  const options = () => [...document.querySelectorAll("[role=option]")];
  await sees(() => expect(options().map((o) => o.textContent)).toEqual(["Friends", "Family", "Work"]));
  await press(options()[2]);
  await sees(() => expect(box.querySelector("h1")!.textContent).toBe("Work"));
});

test("a mark is explained where it is drawn, and a name that is looked for is all that is shown", async () => {
  await real({ statements: only({ "place-friends": both("Bo", { effect: "deny" }), "room-flat": [...both("Bo"), ...crowd(60)] }) });
  expect(box.querySelector(".manage-legend ul")!.textContent).toContain("Given, but shut out of all around it");
  expect(box.querySelector(".manage-legend ul")!.textContent).not.toContain("Looks after it");
  expect(box.querySelector(".manage-legend ul")!.textContent).not.toContain("Given for all of it");
  expect(box.querySelector(".soul.any")).not.toBeNull();
  await find("bo");
  await sees(() => expect(souls()).toEqual(["Bo"]));
  expect(box.querySelector(".soul.any")).toBeNull();
  await find("nobody");
  await sees(() => expect(said()).toEqual(["Nobody here has that name."]));
  expect([box.querySelector(".reach"), box.querySelector(".manage-legend ul")]).toEqual([null, null]);
});

test("whoever looks after nothing gets no tabs, and a way to their own page", async () => {
  await open("people", { places: () => [], until: ".nothing" });
  expect(box.querySelector(".tabs")).toBeNull();
  expect([...box.querySelectorAll("a")].map((a) => a.textContent)).toEqual(["Go to your own page"]);
});

test("what changed for somebody is told newest first, a few at a time, what was done at once as one", async () => {
  await open();
  await press(row("Mei").querySelector("button"));
  const lines = () => [...box.querySelectorAll(".changes li")].map((li) => li.textContent);
  await sees(() => expect(lines()).toHaveLength(5));
  expect(lines()[0]).toContain("Taken back: TalkFlat 12, Tue");
  expect(lines()[3]).toContain("Taken back: Add peopleAll of Friends, ");
  await press(button(box, "Show earlier"));
  expect(lines()).toHaveLength(8);
  expect(lines().filter((line) => line!.includes("from the member list"))).toHaveLength(1);
  await make(button(at("#lifts"), "Look"));
  await sees(() => expect(lines()[0]).toContain("Given: Look#lifts in Crag club, "));
});

test("a row pressed at the end of the board brings the beginning of its person into sight, and stays there itself", async () => {
  await open();
  const board = box.querySelector<HTMLElement>(".reachw")!, last = row("Anyone else"), rect = (top: number, height: number) => ({ top, height, bottom: top + height }) as DOMRect;
  vi.stubGlobal("innerHeight", 800);
  vi.spyOn(board, "getBoundingClientRect").mockReturnValue(rect(100, 600));
  Object.defineProperties(board, { scrollHeight: { value: 1_200 }, clientHeight: { value: 600 }, scrollTop: { value: 400, writable: true } });
  Object.defineProperty(board.querySelector("thead"), "offsetHeight", { value: 100 });
  const rows = vi.spyOn(last, "getBoundingClientRect").mockReturnValue(rect(640, 56)), { prototype } = HTMLTableRowElement, { getBoundingClientRect: any } = prototype;
  vi.spyOn(prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) { return this.className === "opened" ? rect(696, 900) : any.call(this); });
  const [inBox, onPage] = [vi.fn(), vi.fn()];
  board.scrollBy = inBox;
  vi.stubGlobal("scrollBy", onPage);
  await press(last.querySelector("button"));
  // Of 240 there are 4 to be seen; the board can go 200 further, and the page does the rest.
  expect([inBox, onPage].map((f) => f.mock.calls.map(([o]) => o.top))).toEqual([[200], [36]]);
  await press(last.querySelector("button"));
  // On a low screen the row goes no higher than the names of the rooms.
  rows.mockReturnValue(rect(250, 56));
  vi.mocked(board.getBoundingClientRect).mockReturnValue(rect(100, 210));
  vi.mocked(prototype.getBoundingClientRect).mockImplementation(() => rect(306, 900));
  await press(last.querySelector("button"));
  expect(inBox.mock.calls.at(-1)![0].top).toBe(50);
});

test("what a search found is asked for again as well while it is not in force yet", async () => {
  const every = setInterval;
  let settled = false;
  await real({ statements: only({ "room-flat": crowd(60) }) }, (_, body) => (body.includes("Theo") && body.includes("subjects") ? new Response(JSON.stringify({ outcome: "ok", when: "2026-12-01T00:00:00Z", from: { source: "management.subjects", complete: true, failed: [] }, scope: null, trace: null, payload: { items: [{ subject: { id: "person-theo", name: "Theo" }, statements: both("Theo", { in_force: settled }).map(({ subject: _s, ...s }) => ({ ...s, resource: "room-flat" })) }], order: "anyone,name,id", complete: true, next_cursor: null } }), { headers: { "Content-Type": "application/json" } }) : null));
  vi.stubGlobal("setInterval", (does: () => void, ms: number) => every(does, ms / 40));
  await find("Theo");
  await sees(() => expect(knots("Theo", "data-pending")[1]).toBe("true"));
  settled = true;
  await sees(() => expect(knots("Theo", "data-pending")[1]).toBeNull());
});

test("nobody moves when they are given something, whatever it is", async () => {
  await open();
  const first = souls();
  await press(row("Mei").querySelector("button"));
  await press(box.querySelector("[role=switch][aria-labelledby^=k-manage_members]"));
  await press(button(box, "Give it"));
  await sees(() => expect(box.querySelector(".theirs input")).not.toBeNull());
  await press(box.querySelector(".theirs input"));
  await press(button(box, "Give it"));
  await sees(() => expect(row("Mei").querySelector("b svg")).not.toBeNull());
  expect(souls()).toEqual(first);
});

test("after one's own management action is given up the focus is on one's own row", async () => {
  await open();
  await press(row("You").querySelector("button"));
  await press(box.querySelector("[role=switch][aria-labelledby^=k-manage_members]"));
  await act(async () => button(box, "Give it up")!.focus());
  await press(button(box, "Give it up"));
  await sees(() => expect(box.querySelector("#k-manage_members-place-friends")!.closest(".kept")!.querySelector("[role=switch]")).toBeNull());
  expect(document.activeElement).toBe(row("You").querySelector("button"));
});

test("the key is explained only where a row has one", async () => {
  await open("people", { statements: only({ "room-flat": [...both("Jonas"), says("Jonas", "delegate")] }) });
  expect([box.querySelector(".soul b svg"), box.querySelector(".manage-legend")!.textContent!.includes("Looks after it")]).toEqual([null, false]);
});

/** What Nora tells of what changed, from the newest back. */
const changed = (all: Partial<Change>[], next_cursor: string | null = null) => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-01T00:00:00Z", from: { source: "management.changes", complete: true }, scope: null, trace: null, payload: {
  items: all.map((c) => ({ kind: "given", resource: "room-flat", subject: { id: "person-jonas", name: "Jonas" }, action: "speak", effect: "allow", source: { kind: "authored", resource: null }, changed_at: "2026-11-01T09:00:00Z", changed_by: null, act: null, ...c })), order: "changed_at desc", complete: true, next_cursor,
} }), { headers: { "Content-Type": "application/json" } });
const lines = () => [...box.querySelectorAll(".changes li")].map((li) => li.textContent);

test("what was taken back at once is one change though its times are a little apart, and nobody is named who is not known", async () => {
  await real({}, (url) => (url.pathname.endsWith("/changes") ? changed([
    { kind: "taken_back", changed_at: "2026-11-02T09:00:00.420Z" }, { kind: "taken_back", action: "view", changed_at: "2026-11-02T09:00:00.150Z" },
    { kind: "given", changed_at: "2026-11-01T09:00:00Z", changed_by: { id: "person-theo", name: "Theo" } }, { kind: "given", action: "view", changed_at: "2026-11-01T08:00:00Z", changed_by: { id: "person-theo", name: "Theo" } },
    { kind: "taken_back", source: { kind: "member_list", resource: null }, changed_at: "2026-10-01T08:00:00Z" },
  ]) : null));
  await press(row("Jonas").querySelector("button"));
  await sees(() => expect(lines()).toHaveLength(4));
  expect(lines()[0]).toMatch(/^Taken back: TalkFlat 12, (2 Nov|Nov 2)$/);
  expect(lines()[1]).toContain("Given: TalkFlat 12, by Theo");
  expect(lines()[3]).toContain("No longer given: TalkFlat 12, from the member list");
});

test("what Nora says was one act is one change however far apart, and two acts of one moment are two, each with who did it", async () => {
  const theo = { id: "person-theo", name: "Theo" }, mei = { id: "person-mei", name: "Mei" };
  await real({}, (url) => (url.pathname.endsWith("/changes") ? changed([
    { kind: "taken_back", act: "b", changed_by: mei, changed_at: "2026-11-02T09:00:09Z" }, { kind: "taken_back", action: "direct", act: "b", changed_by: mei, changed_at: "2026-11-02T09:00:01Z" },
    { act: "a", changed_by: theo }, { action: "direct", act: "c", changed_by: theo },
  ]) : null));
  await press(row("Jonas").querySelector("button"));
  await sees(() => expect(lines()).toHaveLength(3));
  expect(lines().map((line) => /^[^:]+/.exec(line!)![0] + / by \w+/.exec(line!)![0])).toEqual(["Taken back by Mei", "Given by Theo", "Given by Theo"]);
});

test("the changes beyond the first page are read when they are asked for, and one that goes on there is not told by half", async () => {
  await real({}, (url) => (!url.pathname.endsWith("/changes") ? null : url.searchParams.has("cursor") ? changed([{ action: "speak", changed_at: "2026-10-01T09:00:00Z" }]) : changed([{ kind: "taken_back" }, { action: "view", changed_at: "2026-10-01T09:00:00Z" }], "on")));
  await press(row("Jonas").querySelector("button"));
  await sees(() => expect(lines()).toHaveLength(1));
  await press(button(box, "Show earlier"));
  await sees(() => expect(lines()).toHaveLength(2));
  expect(lines()[1]).toContain("Given: Talk");
  expect(button(box, "Show earlier")).toBeUndefined();
});

test("that changes cannot be read is said, and not that there are none", async () => {
  await real({}, (url) => (url.pathname.endsWith("/changes") ? new Response("", { status: 503 }) : null));
  await press(row("Jonas").querySelector("button"));
  await sees(() => expect(box.querySelector(".person1 .note.bad")!.textContent).toContain("What changed can't be read right now."));
  expect(box.textContent).not.toContain("No changes to show");
});

test("that it is not known who has a passkey is said, and never as a no", async () => {
  await real({}, async (url) => {
    if (!url.pathname.endsWith("/people")) return null;
    const { sampleFetch } = await import("../api/sample/fetch");
    const said = (await (await sampleFetch(new Request(url))).json()) as { from: object; payload: { items: Known[] } };
    return new Response(JSON.stringify({ ...said, from: { ...said.from, complete: false, failed: ["people.proofs"] }, payload: { ...said.payload, items: said.payload.items.map((p) => ({ ...p, ready: null })) } }), { headers: { "Content-Type": "application/json" } });
  });
  expect(box.textContent).toContain("Who has a passkey or an authenticator app can't be told right now.");
  await press(row("Jonas").querySelector("button"));
  expect(box.textContent).not.toContain("Jonas needs a passkey");
});

test("whoever loses what they looked after while the page is open is told so", async () => {
  let mine = true;
  const { client } = await real({ places: (all) => (mine ? all : []) });
  mine = false;
  await act(async () => void client.invalidateQueries({ queryKey: ["managed", "people"] }));
  await sees(() => expect(box.textContent).toContain("You don't look after Friends any more."));
  expect([box.querySelector(".reach"), box.querySelector(".tabs")]).toEqual([null, null]);
});

test("where Nora knows nobody yet, that is said", async () => {
  await real({ people: alone, statements: only({}) });
  await sees(() => expect(said()).toEqual(["Nobody that Nora knows is here yet."]));
});

/** One page of a list as Nora gives it. */
const page = (items: object[], next_cursor: string | null = null) => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-01T00:00:00Z", from: { source: "management", complete: true }, scope: null, trace: null, payload: { items, order: "name,id", complete: true, next_cursor } }), { headers: { "Content-Type": "application/json" } });
const down = () => new Response("", { status: 503 });
const unread = () => [...box.querySelectorAll(".blk .note.bad span")].map((s) => s.textContent);

test("that nobody has a name is not said where only those who hold something could be looked through", async () => {
  await real({ people: alone, statements: only({ "room-flat": crowd(120) }) }, (_, body) => (body.includes('"people"') ? down() : null));
  await find("nobody");
  await sees(() => expect(unread()).toEqual(["People can't be read right now."]));
  expect(said()).toEqual([]);
});

test("nor where it can't be read who is there at all", async () => {
  await real({ statements: only({ "room-flat": crowd(20) }) }, (url) => (url.pathname.endsWith("/people") ? down() : null));
  await find("nobody");
  await sees(() => expect(souls()).toEqual([]));
  expect([said(), unread()]).toEqual([[], ["People can't be read right now."]]);
});

test("nobody is drawn as having nothing because of somebody who came to be there between the two reads", async () => {
  const who = (name: string) => ({ id: `person-${name.toLowerCase()}`, name }), talks = (name: string) => ({ subject: who(name), statements: both(name).map(({ subject: _, ...s }) => ({ ...s, resource: "room-flat" })) });
  let fails = true;
  await real({}, (url) => {
    if (url.pathname.endsWith("/people")) return page(url.searchParams.has("cursor") ? [] : ["Ana", "Cleo", "Dora"].map((name) => ({ ...who(name), suspended: false, ready: true, accounts: [], member_lists: [] })), url.searchParams.has("cursor") ? null : "on");
    if (!url.pathname.endsWith("/subjects") || url.searchParams.has("action")) return null;
    if (url.searchParams.has("cursor")) return fails ? down() : page([talks("Cleo")]);
    return page([talks("Ana"), talks("bea")], "on");
  });
  expect(souls()).toEqual(["Ana"]);
  fails = false;
  await press(button(box, "Show more people"));
  await sees(() => expect(souls().slice(0, 3)).toEqual(["Ana", "Cleo", "Dora"]));
  expect(knots("Cleo")[1]).toBe("talk");
});

test("somebody is said to be in the rooms they are in, and what they would only be let in to stands apart", async () => {
  await open("people", { statements: only({ "place-friends": both("Jonas"), "room-crag-lifts": both("Lin") }) });
  const told = async (name: string) => { await press(row(name).querySelector("button")); return [...box.querySelectorAll(".sum p")].map((p) => [p.textContent, p.className]); };
  expect([row("Jonas"), row("Lin")].map((r) => r.querySelector("th .small")!.textContent)).toEqual(["Crag club", "Let in, but not there"]);
  expect(await told("Jonas")).toEqual([
    ["Is in Crag club, and may talk and look there.", ""],
    ["Would also be let in to: Sunday hikers, Flat 12", "small soft"], ["Let in, but it isn't known whether they are there: Kyoto in March", "small soft"],
  ]);
  expect(await told("Lin")).toEqual([["Is in Flat 12, where nothing was given to them.", ""], ["Would also be let in to: #lifts in Crag club", "small soft"]]);
});

test("a room tells who is there, apart who would be let in, and where its list cannot be read that this is not known", async () => {
  await open("rooms", { statements: only({ "place-friends": both("Jonas") }) });
  const opened = async (name: string) => {
    await press([...box.querySelectorAll(".room .head")].find((b) => b.querySelector("b")!.textContent === name));
    await sees(() => expect(box.querySelector(".there section")).not.toBeNull());
    return [...box.querySelectorAll(".there section")].map((s) => [s.querySelector("h4")!.textContent, [...s.querySelectorAll("li")].map((li) => li.textContent), s.querySelector("p")?.textContent]);
  };
  expect(await opened("Flat 12")).toEqual([["Who is there", ["You", "Bo", "Lin", "Theo"], undefined], ["Let in, but not there", ["Jonas"], undefined]]);
  expect((await opened("#lifts"))[0]).toEqual(["Who is in Crag club", ["You", "Ada", "Jonas", "Mei", "Theo", "Tobias", "Somebody"], undefined]);
  expect(await opened("Kyoto in March")).toEqual([["Who is there", [], "Nora can't tell who is there."], ["Let in, not known if there", ["Jonas"], undefined]]);
});

test("how this Nora is set up is there for whoever looks after the primary unit, and nothing says so to anybody else", async () => {
  await open("nora", { until: ".wayin" });
  const ways = [...box.querySelectorAll(".wayin")].map((w) => [w.querySelector("b")!.textContent, w.querySelector(".st")!.textContent]);
  expect(ways).toEqual([["Signal", "Connected"], ["WhatsApp", "Needs you"], ["Discord", "Connected"], ["Instagram", "Switched off"], ["Telegram", "Connected"], ["Life360", "Connected"]]);
  expect(box.textContent).toContain("Talkingtalker-large");
  // All of it is to read, but for the feature that is switched here and the WhatsApp that was signed out.
  expect([...box.querySelectorAll("input:not([aria-hidden=true]), [role=switch], .wayin button")].map((b) => b.getAttribute("aria-labelledby") ?? b.textContent)).toEqual(["feature-gallery", "Link again"]);
  await act(async () => root!.unmount());
  box.remove();
  await open("nora", { places: (all) => all.map((p) => ({ ...p, primary: p.kind === "unit" ? false : null })) });
  expect([box.querySelector(".wayin, [role=switch]"), box.querySelector(".tabs")!.textContent, box.querySelectorAll(".soul").length > 0]).toEqual([null, "PeopleRooms", true]);
});

const lever = () => box.querySelector<HTMLElement>("[aria-labelledby=feature-gallery]");
const gallery = () => [lever()?.getAttribute("aria-checked"), lever()?.closest(".kept")!.querySelector("span:last-child")!.textContent];

test("the pictures are switched for everybody once somebody proved who they are, and it is said by whom", async () => {
  await open("nora", { until: ".wayin" });
  const { sampleState } = await import("../api/sample/state");
  sampleState.signedInAgain = false;
  expect(gallery()).toEqual(["true", expect.stringMatching(/^On since .*, by Theo$/)]);
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect([sampleState.gallery.on, lever()!.getAttribute("aria-checked")]).toEqual([true, "true"]);
  await press(button(box, "leave"));
  sampleState.signedInAgain = true;
  await sees(() => expect(lever()!.hasAttribute("disabled")).toBe(false));
  await press(lever());
  await sees(() => expect(gallery()).toEqual(["false", expect.stringMatching(/^Off since .*, by Ines$/)]));
  expect(sampleState.gallery.on).toBe(false);
});

test("a switch that Nora refuses stays as it stands, and that is said", async () => {
  await open("nora", { until: ".wayin" });
  const { routes } = await import("../api/sample/fetch");
  const door = routes.find(([method, path]) => method === "POST" && path.test("/v1/management/operations"))!;
  door[2] = () => new Response(JSON.stringify({ outcome: "denied", when: "2026-10-25T08:00:00Z", payload: null }), { headers: { "Content-Type": "application/json" } });
  await press(lever());
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBeTruthy());
  expect(lever()!.getAttribute("aria-checked")).toBe("true");
});

/** Presses *Link again* as somebody who proved who they are, and has the page look for the `looks`th time. */
async function linking(ends = "linked", looks = 1) {
  await open("nora", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends } });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector("[role=status]")?.textContent).toBe("Asking WhatsApp for a code."));
  sampleState.relink!.looks = looks;
  return sampleState;
}
const linkSays = () => box.querySelector(".again [role=status]")?.textContent;

test("WhatsApp is linked again with a code that is drawn on the page, and the button goes once it is", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")?.getAttribute("aria-label")).toBe("Code to scan with WhatsApp"));
  expect([box.querySelector(".again .qr")!.getAttribute("viewBox"), linkSays()]).toEqual(["0 0 65 65", expect.stringContaining("tap Link a device and scan this")]);
  state.relink!.looks = 12;
  await sees(() => expect(box.querySelector(".wayin:nth-child(2) .st")!.textContent).toBe("Connected"));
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
  await open("nora", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: false, relink: null });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(sampleState.relink).toBeNull();
});
