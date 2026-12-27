import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api, Unavailable, Unserved, type Schemas } from "../api/client";
import { ok, page, people } from "../api/sample/common";
import { samplePlaces } from "../api/sample/days";
import { offerItem } from "../api/sample/offers";
import { announce, sampleState } from "../api/sample/state";
import * as merged from "../api/sample/merged";
import * as threads from "../api/sample/threads";
import { useLiveChanges } from "../shell/live";
import { present } from "../shell/session";
import { CardView } from "./CardView";
import { q } from "../api/queries";
import { WaitingDrafts } from "./Drafts";

let box: HTMLElement, root: Root;
const compared = (...options: object[]) => ({ blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Compare", props: { offer: "offer-dinner", options } }] } });
async function open(spec: unknown, what = <CardView spec={spec} blobs={[]} message="m1" />) {
  const Live = () => { useLiveChanges(); return what; };
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Live /></QueryClientProvider>));
}
const shows = (what: () => void) => vi.waitFor(async () => { await act(async () => {}); what(); }, { timeout: 2_000 });
/** Nora's own answers in place of the sample's: what a read of a path gives, by its id, and what an operation came to. */
function nora({ get, post }: { get?: (path: string, id: string | undefined) => object | null | undefined; post?: (asked: Record<string, string>) => object | null }) {
  const GET = api.GET.bind(api) as unknown as (...asked: unknown[]) => unknown, sent: Record<string, string>[] = [];
  vi.spyOn(api, "GET").mockImplementation(((path: string, asked: { params?: { path?: { id: string } } }) => {
    const found = get?.(path, asked?.params?.path?.id);
    return found === undefined ? GET(path, asked) : Promise.resolve({ data: found ? ok(found) : { ...ok(null), outcome: "nothing_found" }, response: new Response() });
  }) as never);
  if (post) vi.spyOn(api, "POST").mockImplementation((async (_: string, { body }: { body: Record<string, string> }) => {
    sent.push(body);
    const payload = post(body);
    if (!payload) throw new TypeError("no way to Nora");
    return { data: { outcome: "complete", payload, ...payload }, response: new Response() };
  }) as never);
  return sent;
}
const OFFER = "/v1/graph/offers/{id}", DRAFTS = "/v1/graph/drafts", DRAFT = "/v1/graph/drafts/{id}";
const offered = (more: Partial<Schemas["OfferItem"]>) => ({ ...offerItem("offer-dinner")!, ...more });
const buttons = () => [...box.querySelectorAll("button")].map((b) => [b.getAttribute("aria-label"), b.textContent, b.getAttribute("aria-pressed"), b.disabled]);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  present({ person: people.you, operator: false });
  box = document.createElement("div");
});
afterEach(async () => { await act(async () => root.unmount()); sampleState.picks.delete(`offer-dinner/${people.you.id}`); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test("an offer's options are compared by its own names and taken there, whatever the card says of them", async () => {
  await open(compared({ id: "kiln", best: true, facts: [{ label: "Seats", value: "Eight" }] }, { id: "nowhere", facts: [{ label: "Seats", value: "None" }] }));
  await shows(() => expect(buttons()).toEqual([["Take Harbour Lane", "Take this", "false", false], ["Take Kiln Street", "Take this", "false", false]]));
  expect([...box.querySelectorAll("li")].map((li) => [li.querySelector("b")?.textContent, li.hasAttribute("data-best"), li.textContent!.includes("Eight")])).toEqual([["Harbour Lane", false, false], ["Kiln Street", true, true]]);
  expect(box.textContent).not.toContain("None");
  await act(async () => box.querySelectorAll("button")[1]!.click());
  await shows(() => expect(buttons().map((b) => b[2])).toEqual(["false", "true"]));
});

const chips = { blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Offer", props: { id: "offer-dinner" } }] } };
const PAST = "2020-01-01T00:00:00Z";
test.each<[Partial<Schemas["OfferItem"]>, string]>([
  [{ state: "closed", can_pick: false }, "This question is closed."],
  [{ until: PAST }, "This question is closed."],
  [{ state: "closed", can_pick: false, mine: "harbour" }, "You picked Harbour Lane. This question is closed."],
  [{ can_pick: false, people: [people.theo, people.mei] }, "Nora asked Theo and Mei."],
  [{ can_pick: false }, "You can't answer in Sunday hikers now."],
])("an offer that is %o takes no pick, and says why", async (more, says) => {
  nora({ get: (path) => (path === OFFER ? offered(more) : undefined) });
  await open(chips);
  await shows(() => expect(box.textContent).toContain(says));
  expect([...box.querySelectorAll("button")].map((b) => b.disabled)).toEqual([true, true]);
});

test("who will see a pick is said before it is made, and an option she may not name is never shown by its id", async () => {
  nora({ get: (path) => (path === OFFER ? offered({ options: [{ id: "a1", label: null, people: [] }], room: { id: "r", name: "Flat 12" } }) : undefined) });
  await open(chips);
  await shows(() => expect(box.textContent).toBe("An option Nora can't name hereFlat 12 will see your pick."));
});

test("a question that was asked anew says so, and the new one is answered in its place", async () => {
  nora({ get: (path, id) => (path !== OFFER ? undefined : id === "offer-dinner" ? offered({ state: "replaced", can_pick: false, replacement: "offer-new" }) : offered({ id: "offer-new", question: "Which day?", options: [{ id: "fri", label: "Friday", people: [] }] })) });
  await open(chips);
  await shows(() => expect([...box.querySelectorAll("button")].map((b) => [b.textContent, b.disabled])).toEqual([["Harbour Lane", true], ["Kiln Street", true], ["Friday", false]]));
  expect(box.textContent).toMatch(/Nora has asked this anew\.Which day\?/);
});

test("a pick that is refused says why in words, and nothing is shown as picked", async () => {
  const sent = nora({ post: () => ({ outcome: "rejected", reason: "offer_closed" }) });
  await open(chips);
  await shows(() => expect(box.querySelectorAll("button")).toHaveLength(2));
  await act(async () => box.querySelectorAll("button")[1]!.click());
  await shows(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("This question closed before your pick arrived, so it does not count."));
  expect(sent).toMatchObject([{ kind: "pick", subject: "offer-dinner", option: "kiln" }]);
  expect([...box.querySelectorAll("button")].map((b) => b.ariaPressed ?? b.getAttribute("aria-pressed"))).toEqual(["false", "false"]);
});

test("a pick that got no answer keeps its id, until another one stands: going back to it is a pick of its own", async () => {
  let lost = true;
  const sent = nora({ post: () => { const gone = lost; lost = false; return gone ? null : { outcome: "complete" }; } });
  await open(chips);
  await shows(() => expect(box.querySelectorAll("button")).toHaveLength(2));
  const press = async (n: number, count: number) => { await act(async () => box.querySelectorAll("button")[n]!.click()); await shows(() => expect([sent.length, box.querySelector("[aria-disabled=true]")]).toEqual([count, null])); };
  await press(0, 1);
  expect(box.querySelector("[role=alert]")!.textContent).toBe("Nora did not answer. Try again.");
  await press(1, 2);
  await press(0, 3);
  expect(sent.map((s) => sent.findIndex((o) => o.id === s.id))).toEqual([0, 1, 2]);
});

const DRAFT_ITEM: Schemas["DraftItem"] = { id: "d", room: { id: "room-hikers", name: "Sunday hikers" }, platform: "signal", said_as: "Ines", text: "I'll be late.", until: "2999-01-01T09:00:00Z", state: "waiting", reason: null, made_at: "2026-12-20T08:00:00Z", approved_at: null, settled_at: null, message: null };
const draftCard = { blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Draft", props: { id: "d" } }] } };
const status = () => box.querySelector("[role=status]")!.textContent;

test("before the yes a draft shows the exact words and the room they go to, and it is on its way only once Nora says so", async () => {
  let now = DRAFT_ITEM, answer = (_: object) => {};
  nora({ get: (path) => (path === DRAFT ? now : undefined) });
  vi.spyOn(api, "POST").mockReturnValue(new Promise((done) => { answer = (payload) => done({ data: { outcome: "complete", payload }, response: new Response() } as never); }) as never);
  document.body.append(box);
  await open(draftCard);
  await shows(() => expect(box.querySelector("blockquote")?.textContent).toBe("Ines: I'll be late."));
  expect(box.textContent).toContain("To Sunday hikers on Signal, from you");
  await act(async () => { box.querySelector("button")!.focus(); box.querySelector("button")!.click(); });
  expect([box.querySelector("button")!.textContent, status()]).toEqual(["Sending", expect.stringContaining("You can send this until")]);
  now = { ...DRAFT_ITEM, state: "approved" };
  await act(async () => answer({ kind: "approval", state: "approved" }));
  await shows(() => expect([status(), box.querySelector("button")]).toEqual(["On its way", null]));
  expect(document.activeElement).toBe(box.querySelector("[role=status]"));
  now = { ...DRAFT_ITEM, state: "sent" };
  await act(async () => announce("drafts"));
  await shows(() => expect(status()).toBe("Sent"));
  box.remove();
});

test("words that newer ones replaced are refused, and the new ones are shown with a yes of their own", async () => {
  let old = DRAFT_ITEM;
  const newer = { ...DRAFT_ITEM, id: "e", text: "I'll be half an hour late." };
  const sent = nora({
    get: (path, id) => (path === DRAFT ? (id === "d" ? old : newer) : path === DRAFTS ? page([newer, old]) : undefined),
    post: ({ subject }) => { if (subject !== "d") return { outcome: "complete", kind: "approval", state: "approved" }; old = { ...old, state: "lapsed", reason: "replaced" }; return { outcome: "rejected", kind: "approval", reason: "draft_not_waiting", state: "lapsed" }; },
  });
  await open(draftCard);
  await shows(() => expect(box.querySelectorAll("button")).toHaveLength(1));
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect([...box.querySelectorAll("blockquote")].map((b) => b.textContent)).toEqual(["Ines: I'll be late.", "Ines: I'll be half an hour late."]));
  expect([status(), sent.map((s) => [s.kind, s.subject])]).toEqual(["Newer words took its place, so it was not sent.", [["approval", "d"]]]);
  expect(box.querySelectorAll("button")).toHaveLength(1);
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect(sent.map((s) => s.subject)).toEqual(["d", "e"]));
});

test("a list that still holds the replaced words as waiting does not offer them again as the newer ones", async () => {
  let old = DRAFT_ITEM;
  nora({
    get: (path) => (path === DRAFT ? old : path === DRAFTS ? page([DRAFT_ITEM]) : undefined),
    post: () => { old = { ...old, state: "lapsed", reason: "replaced" }; return { outcome: "rejected", kind: "approval", reason: "draft_not_waiting", state: "lapsed" }; },
  });
  await open(draftCard);
  await shows(() => expect(box.querySelectorAll("button")).toHaveLength(1));
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect(status()).toBe("Newer words took its place, so it was not sent."));
  await act(async () => void (await new Promise((r) => setTimeout(r, 50))));
  expect([box.querySelectorAll("blockquote").length, box.textContent!.includes("These are Nora's words now")]).toEqual([1, false]);
});

test("a yes that got no answer is not shown as sent, and the same one can be given again", async () => {
  let lost = true;
  const sent = nora({ get: (path) => (path === DRAFT ? DRAFT_ITEM : undefined), post: () => { const gone = lost; lost = false; return gone ? null : { outcome: "denied" }; } });
  await open(draftCard);
  await shows(() => expect(box.querySelectorAll("button")).toHaveLength(1));
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not answer. Try again."));
  expect([box.querySelector("button")!.textContent, box.textContent!.includes("On its way")]).toEqual(["Send it", false]);
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("You can't speak in that room now. Nothing was done."));
  expect(sent[0]!.id).toBe(sent[1]!.id);
});

/** The page reads them and hands them down. */
const Waits = () => <WaitingDrafts drafts={useQuery(q.drafts)} />;

test("words that wait and were asked for in another chat are listed, and those that were sent stay with that for as long as one looks", async () => {
  const drafts: Schemas["DraftItem"][] = [{ ...DRAFT_ITEM, message: null }, { ...DRAFT_ITEM, id: "old", text: "Long gone.", state: "sent" }, { ...DRAFT_ITEM, id: "here", message: "m1", text: "Asked for here." }];
  nora({
    get: (path, id) => (path === DRAFTS ? page([...drafts]) : path === DRAFT ? drafts.find((d) => d.id === id) : undefined),
    post: () => { drafts[0] = { ...drafts[0]!, state: "sent" }; return { outcome: "complete", kind: "approval", state: "approved" }; },
  });
  await open(null, <Waits />);
  await shows(() => expect([...box.querySelectorAll("blockquote")].map((b) => b.textContent)).toEqual(["Ines: I'll be late."]));
  await act(async () => box.querySelector("button")!.click());
  await shows(() => expect([box.querySelector("h2")?.textContent, status()]).toEqual(["Words waiting for your yes", "Sent"]));
});

test("where no words wait, nothing is said of them", async () => {
  nora({ get: (path) => (path === DRAFTS ? null : undefined) });
  await open(null, <Waits />);
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(box.textContent).toBe("");
});

test.each<[Partial<Schemas["DraftItem"]>, string]>([
  [{ state: "uncertain" }, "This may have arrived. Nora won't send it a second time."],
  [{ state: "sent" }, "Sent"],
  [{ state: "lapsed", reason: "replaced" }, "Newer words took its place, so it was not sent."],
  [{ state: "lapsed", reason: "said" }, "This was already said there, so it was not sent again."],
  [{ state: "refused", reason: "guard" }, "Nora may not say this there, so it was not sent."],
  [{ until: "2020-01-01T09:00:00Z" }, "Its time passed, so it was not sent."],
  [{ text: null, state: "refused", reason: "guard" }, "Nora can't say these words there."],
  [{ room: null, platform: null, state: "sent" }, "To a room you can't see now, from you"],
  [{ room: { id: "r", name: null }, state: "sent" }, "To a room without a name on Signal, from you"],
])("a draft that is %o cannot be sent, and says why", async (more, says) => {
  nora({ get: (path) => (path === DRAFT ? { ...DRAFT_ITEM, ...more } : undefined) });
  await open(draftCard);
  await shows(() => expect(box.textContent).toContain(says));
  expect(box.querySelector("button")).toBeNull();
});

test("of what no route gives yet a card says nothing, and what could not be read it does say", async () => {
  let why = new Unserved();
  vi.spyOn(api, "GET").mockImplementation((async () => (why instanceof Unserved ? { error: { error: "not_found" }, response: new Response(null, { status: 404 }) } : { error: { when: "w" }, response: new Response(null, { status: 503 }) })) as never);
  await open(chips);
  await shows(() => expect(box.querySelector(".card")!.childNodes).toHaveLength(0));
  await act(async () => root.unmount());
  why = new Unavailable("w");
  await open(chips);
  await shows(() => expect(box.querySelector(".card .note")?.textContent).toContain("The options can't be read right now."));
});

vi.mock("@tanstack/react-router", async (whole) => ({ ...(await whole<object>()), Link: ({ to, params, children }: { to: string; params?: { id: string }; children: ReactNode }) => <a href={to.replace("$id", params?.id ?? "")}>{children}</a> }));
const way = (kind: string, id: string) => ({ blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Open", props: { kind, id } }, { type: "Note", props: { title: "Bring water" } }] } });
test("a card leads to a record by its own read, also to one that the lists have let go of, and says so", async () => {
  const [some] = threads.sampleThreads();
  vi.spyOn(threads, "sampleThreads").mockReturnValue([{ ...some!, id: "gone-by", text: "The boiler", state: "settled" }]);
  await open(way("thread", "gone-by"));
  await shows(() => expect(box.querySelector("a")?.textContent).toBe("The boilerNo longer open"));
  expect(box.querySelector("a")!.getAttribute("href")).toBe("/threads/gone-by");
  await act(async () => root.unmount());
  await open(way("document", "doc-rota"));
  await shows(() => expect(box.querySelector("a")?.textContent).toBe("Who cleans whatArchived"));
});

test("a person and a place are led to as well, and none of the four kinds is told as one that can't be shown yet", async () => {
  const [some] = threads.sampleThreads(), [place] = samplePlaces();
  const to = async (kind: string, id: string) => { await open(way(kind, id)); await shows(() => expect(box.querySelector("a")).not.toBeNull()); const at = box.querySelector("a")!; const said = [at.getAttribute("href"), at.textContent, box.querySelector(".unserved, .note")]; await act(async () => root.unmount()); return said; };
  expect(await to("person", people.theo.id)).toEqual([`/people/${people.theo.id}`, "Theo", null]);
  expect(await to("place", place!.id)).toEqual(["/circle", place!.name, null]);
  expect((await to("thread", some!.id))[2]).toBeNull();
  expect((await to("document", "doc-hill"))[2]).toBeNull();
});

test("a record that is not there for the reader is said to be so, without its id, and one that cannot be read is no such record; the rest of the card stands", async () => {
  await open(way("document", "doc-secret"));
  await shows(() => expect(box.textContent).toContain("Something here is not available to you now."));
  expect([box.textContent!.includes("doc-secret"), box.textContent!.includes("Bring water"), box.querySelector("a")]).toEqual([false, true, null]);
  await act(async () => root.unmount());
  vi.spyOn(merged, "documentItem").mockImplementation(() => { throw new Error("away"); });
  await open(way("document", "doc-hill"));
  await shows(() => expect(box.querySelector(".note.bad")).not.toBeNull());
  expect([box.textContent!.includes("not available to you"), box.textContent!.includes("Bring water")]).toEqual([false, true]);
});

test("a card in blocks of a later kind is left out, for her words say it all", async () => {
  await open({ ...way("document", "doc-hill"), blocks: 2 });
  expect(box.childElementCount).toBe(0);
});
