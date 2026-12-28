import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { answering, gone, main, open, press, rows, sees } from "./inTest";

const first = `wake:${"1".padStart(64, "0")}`;
const changeId = (n: number) => String(n).padStart(32, "0");
const steps = () => [...main().querySelectorAll(".cp-order > li")].map((li) => [...li.children].map((c) => c.textContent).filter(Boolean));
const facts = () => Object.fromEntries([...main().querySelectorAll(".told > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent]));
const head = () => [main().querySelector("h1")!.textContent, main().querySelector(".top .soft")!.textContent, main().querySelector(".top .st")?.textContent];
const now = () => main().querySelector(".cp-back-to ~ p .cp-go")?.getAttribute("href");
const sample = () => import("../api/sample/panel");

test("a pass leads to an address of its own, with each thing that it did in its order and what its calls cost", async () => {
  await open("activity");
  await press(rows()[0]);
  await sees(() => expect(main().querySelector(".cp-all a")).not.toBeNull());
  expect(main().querySelector(".cp-all a")!.getAttribute("href")).toBe(`/panel/activity/pass-${encodeURIComponent(first)}`);
  await gone();
  await open("activity", { item: `pass-${first}` });
  expect(head()).toEqual(["Answer", expect.stringMatching(/^Friends, .+, \d\d:\d\d$/), "Sent"]);
  expect(steps().map(([, what]) => what)).toEqual(["Answering people talker-large-1209", "Used graph_read", "Answering people talker-large-1209", "Sent a message on Telegram"]);
  expect([steps()[0]![0], steps()[0]!.slice(2), steps().at(-1)!.at(-1)]).toEqual(["at the start", [expect.stringMatching(/ sec, [\d.]+K in, 110 out$/), "Done"], "Sent"]);
  expect(facts()).toEqual({ "Woken by": "A message to her", Took: "6.2 sec", Models: "talker-large answered by talker-large-1209 2 calls, 14.1K in, 220 out", "Cost at list price": expect.stringMatching(/^US\$0\.\d\d$/), Tools: "graph_read", "What she sent": "Sent", "What she wrote down": "Nothing that is still held" });
});

test("what it did besides sending stands among the rest with how it ended, what went elsewhere names no place, and of what it wrote down only how much is told", async () => {
  const { pass, passes } = await sample(), wrote = passes({}, null).items.find((x) => x.tools.includes("document_revise"))!, thought = passes({ kind: "reflection" }, null).items[0]!;
  await answering(() => ({ pass: (id: string) => { const of = pass(id); return of && { ...of, acts: [...of.acts, { at: of.acts[0]?.at ?? of.began_at, act: "outside_tool", state: "uncertain" }, { at: of.began_at, act: "helper", state: "failed" }] }; } }));
  await open("activity", { item: `pass-${wrote.id}` });
  const told = steps().map(([, what, ...rest]) => [what, rest.at(-1)]);
  for (const one of [["Wrote in a document", "Done"], ["Used a tool of another service", "Not known"], ["Sent a helper to work", "Failed"], ["Sent a message on Telegram", "Sent"], ["Sent a message elsewhere", "Not sent"]]) expect(told).toContainEqual(one);
  await gone();
  await open("activity", { item: `pass-${thought.id}` });
  expect(facts()["What she wrote down"]).toBe("6 things she took to be so, 1 thing she means to do");
});

test("its parts are what the whole says, and a call without an answer is told as that, with nothing counted that nobody told", async () => {
  const { pass, passes } = await sample();
  for (const { id, models } of passes({}, null).items) {
    const calls = pass(id)!.calls, sum = (what: "input_tokens" | "output_tokens") => (calls.some((c) => c[what] === null) ? null : calls.reduce((n, c) => n + c[what]!, 0));
    expect([id, calls.length, sum("input_tokens"), sum("output_tokens")]).toEqual([id, models[0]!.calls, models[0]!.input_tokens, models[0]!.output_tokens]);
  }
  const failed = passes({ outcome: "failed" }, null).items[0]!;
  await open("activity", { item: `pass-${failed.id}` });
  expect(steps()[0]!.slice(2)).toEqual([expect.stringContaining("tokens not known"), "No answer in time"]);
  expect([facts().Cost ?? facts()["Cost at list price"], facts()["What she sent"], main().querySelector(".top .st")!.textContent]).toEqual(["Not known", "Nothing", "Failed"]);
});

test.each<[string, string, Record<string, string>, string | undefined]>([
  [changeId(1), "Changed a setting: Effort", { "From and to": "Default to Medium" }, "/panel/behaviour/llm.reasoning_effort"],
  [changeId(3), "Theo now looks after Book circle", { Group: "Book circle" }, "/panel/people"],
  [changeId(4), "New version", { "From and to": "8.0.31 to 8.1.0" }, "/panel/instance"],
  [changeId(6), "Added a room: #lifts", { Group: "Friends" }, "/panel/rooms/room-crag-lifts"],
  [changeId(7), "Replaced a key: Google Maps", {}, "/panel/connections/google_maps"],
])("the change %s tells what it was, and leads to how that is now", async (id, what, told, to) => {
  await open("activity", { item: `change-${id}` });
  expect([head()[0], facts(), now()]).toEqual([what, told, to]);
});

test("one that failed says why, and a changed room which part of it, but not what somebody wrote there", async () => {
  await open("activity", { item: `change-${changeId(8)}` });
  expect([head()[2], main().querySelector(".note")!.textContent]).toEqual(["Failed", "Google Maps doesn't take it. It was removed."]);
  await gone();
  const { changeResource } = await import("../api/sample/registry"), { resourceList } = await import("../api/sample/manage"), { changesMade } = await import("../api/sample/record"), room = resourceList().payload!.items.find((x) => x.id === "room-crag-lifts")!;
  const { reason } = changeResource({ kind: "change_resource", subject: room.id, revision: room.revision!, set: { purpose: "a line of somebody" } });
  await open("activity", { item: `change-${changesMade()[0]!.id}` });
  expect([reason ?? null, facts()["What of it"], main().textContent!.includes("a line of somebody"), JSON.stringify(changesMade()[0]).includes("a line of somebody")]).toEqual([null, "What it is for", false, false]);
});

test("where what was changed is not there any more, or its page is not theirs, nothing leads there", async () => {
  await open("activity", { item: `change-${changeId(6)}`, places: (all) => all.filter((x) => x.id !== "room-crag-lifts") });
  expect([head()[0], now()]).toEqual(["Added a room: #lifts", undefined]);
});

test("an address of something that is on no record says so", async () => {
  for (const item of ["pass-nothing", "change-nothing", "nothing"]) {
    await open("activity", { item });
    expect(main().textContent).toContain("There is no such record.");
    await gone();
  }
});

test("one that the list has already stands at once while all of it is read, and stays with a word where that can't be", async () => {
  const real = (url: URL) => (url.pathname === `/v1/management/passes/${encodeURIComponent(first)}` ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null);
  await open("activity", { item: `pass-${first}`, real });
  expect([main().querySelector(".cp-order"), main().querySelector(".note.bad")!.textContent]).toEqual([null, expect.stringContaining("can't be read right now")]);
  await gone();
  const { client } = await open("activity", { real });
  await gone();
  await open("activity", { item: `pass-${first}`, real, read: client });
  await sees(() => expect([head(), facts()["Woken by"], facts().Cost, main().querySelector(".note.bad")?.textContent]).toEqual([["Answer", expect.stringContaining("Friends"), "Sent"], "A message to her", undefined, expect.stringContaining("What it did one after the other can't be read right now")]));
});

test("a change that the list has stands with a word where it can't be read again", async () => {
  const real = (url: URL) => (url.pathname === `/v1/management/configuration-changes/${changeId(1)}` ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null), { client } = await open("activity", { real });
  await gone();
  await open("activity", { item: `change-${changeId(1)}`, real, read: client });
  await sees(() => expect([head()[0], main().querySelector(".note.bad")?.textContent]).toEqual(["Changed a setting: Effort", expect.stringContaining("can't be read right now")]));
});

test("what she did and what was changed are asked for one at a time by their own ids, by the right to her settings alone", async () => {
  const asked: string[] = [], real = (url: URL) => { asked.push(url.pathname); return null; };
  await open("activity", { item: `pass-${first}`, real });
  expect([asked.includes(`/v1/management/passes/${encodeURIComponent(first)}`), asked.includes("/v1/management/passes"), steps().length]).toEqual([true, false, 4]);
  await gone();
  await open("activity", { item: `change-${changeId(1)}`, real });
  expect([asked.includes(`/v1/management/configuration-changes/${changeId(1)}`), head()[0]]).toEqual([true, "Changed a setting: Effort"]);
  const { sampleFetch } = await import("../api/sample/fetch"), { standing } = await import("../api/sample/manage"), all = standing.places();
  vi.spyOn(standing, "places").mockImplementation(() => all.map((x) => ({ ...x, actions: x.actions.filter((a) => a !== "manage_settings") })));
  for (const path of [`passes/${encodeURIComponent(first)}`, `configuration-changes/${changeId(1)}`, "prices"]) expect([path, (await (await sampleFetch(new Request(`http://nora.test/v1/management/${path}`))).json() as { outcome: string }).outcome]).toEqual([path, "nothing_found"]);
});

/** One change of a connection, as Nora tells it. */
const ofConnection = (more: object) => (url: URL) => (url.pathname.endsWith("/configuration-changes/x") ? new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { id: "x", change: "credential_given", subject: "telegram", name: "Telegram", before: null, after: null, at: "2026-12-20T08:00:00Z", by: { id: "person-theo", name: "Theo" }, outcome: "done", reason: null, ...more } })) : null);

test("a change of a connection says what was done with which, how it ended and why, and leads to it", async () => {
  for (const [more, says] of [
    [{}, ["Gave a key: Telegram", "Done", undefined]], [{ change: "credential_replaced", outcome: "running" }, ["Replaced a key: Telegram", "Under way", undefined]], [{ change: "connected" }, ["Connected: Telegram", "Done", undefined]],
    [{ change: "paused" }, ["Paused: Telegram", "Done", undefined]], [{ change: "resumed" }, ["Went on with: Telegram", "Done", undefined]], [{ change: "disconnected" }, ["Disconnected: Telegram", "Done", undefined]],
    [{ outcome: "failed", reason: "no_answer" }, ["Gave a key: Telegram", "Failed", "Telegram didn't answer, so nothing was changed."]],
    // What to do about it now is said with the connection, for this was some time ago.
    [{ outcome: "failed", reason: "stale_revision" }, ["Gave a key: Telegram", "Failed", "Somebody else had changed this connection meanwhile, so nothing was changed."]],
    [{ outcome: "failed", reason: "a_later_word" }, ["Gave a key: Telegram", "Failed", "It didn't work out, and nothing was changed."]],
  ] as const) {
    await open("activity", { item: "change-x", real: ofConnection(more) });
    expect([head()[0], head()[2], main().querySelector(".note")?.textContent, now(), facts()]).toEqual([...says, "/panel/connections/telegram", {}]);
    await gone();
  }
});

test("a provider without a name of its own is called by what it is, and one that her settings have no more by its name in them", async () => {
  await open("activity", { item: "change-x", real: ofConnection({ subject: "models", name: "models", outcome: "failed", reason: "turned_away" }) });
  expect([head()[0], main().querySelector(".note")!.textContent]).toEqual(["Gave a key: Model provider", "Model provider doesn't take it. It was removed."]);
  await gone();
  await open("activity", { item: "change-x", real: ofConnection({ subject: "models.older", name: null }) });
  expect(head()[0]).toBe("Gave a key: older");
});

test("the address of something she did is on no record for whoever may manage her connections alone, and is not asked for", async () => {
  const asked: string[] = [], keys = (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x));
  await open("activity", { item: `pass-${first}`, places: keys, real: (url) => { asked.push(url.pathname); return null; } });
  expect([main().textContent!.includes("There is no such record."), asked.filter((path) => path.includes("passes"))]).toEqual([true, []]);
  await gone();
  await open("activity", { item: `change-${changeId(1)}`, places: keys });
  expect(main().textContent).toContain("There is no such record.");
  await gone();
  await open("activity", { item: `change-${changeId(7)}`, places: keys });
  expect(head()[0]).toBe("Replaced a key: Google Maps");
});
