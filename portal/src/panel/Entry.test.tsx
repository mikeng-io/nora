import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { answering, gone, main, open, press, rows, sees } from "./inTest";

const first = `wake:${"1".padStart(64, "0")}`;
const changeId = (n: number) => String(n).padStart(32, "0");
/** Each sort of thing that it did, and below it every single use. */
const steps = () => [...main().querySelectorAll(".log-steps > li")].map((li) => ({ says: [...li.querySelectorAll(":scope > span")].map((c) => c.textContent).filter(Boolean), uses: [...li.querySelectorAll("li")].map((u) => [...u.children].map((c) => c.textContent)) }));
const facts = () => Object.fromEntries([...main().querySelectorAll(".told > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent!.trim()]));
const head = () => [main().querySelector("h1")!.textContent, main().querySelector(".top .soft")!.textContent, main().querySelector(".top .st")?.textContent];
/** What is folded opens with a press, like for anybody. */
const unfold = async () => { for (const fold of main().querySelectorAll<HTMLElement>(".log-fold button[aria-expanded=false]")) await press(fold); };
const at = async (item: string, more: Parameters<typeof open>[1] = {}) => { const all = await open("audit-log", { item, ...more }); await unfold(); return all; };
const now = () => main().querySelector(".cp-back-to ~ p .cp-go")?.getAttribute("href");
const sample = () => import("../api/sample/panel");

test("a pass leads to an address of its own that says what happened, what it looked at and what came of it, with how it went and what it took behind a press", async () => {
  await open("audit-log");
  expect(rows()[0]!.querySelector("a")!.getAttribute("href")).toBe(`/panel/audit-log/pass-${encodeURIComponent(first)}`);
  await gone();
  await open("audit-log", { item: `pass-${first}` });
  expect(head()).toEqual(["Answered a message.", expect.stringMatching(/^.+, \d\d:\d\d, Friends, Nora$/), "Arrived"]);
  expect([main().querySelector(".log-more")!.textContent, main().querySelector(".log-steps"), facts()]).toEqual(["Checked the map.", null, { "What was new": "1 new message", Checked: "the map, once", Learned: "Nothing", Planned: "Nothing", Sent: "Sent a message on Telegram Arrived" }]);
  expect(main().textContent).toContain("What was said is never shown here.");
  await unfold();
  expect(steps()).toEqual([
    { says: ["Thought 2 times", expect.stringMatching(/ sec$/)], uses: [] },
    { says: ["Checked the map", "0.3 sec"], uses: [["place_read", expect.stringMatching(/^after [\d.]+ sec, 2 results$/), "Done"]] },
    { says: ["Wrote in the chat", expect.stringMatching(/ sec$/)], uses: [["message_send", expect.stringMatching(/^after [\d.]+ sec$/), "Done"]] },
  ]);
  expect(facts()).toMatchObject({ Models: "talker-large answered by talker-large-1209 2 calls, 14.1K in, 220 out", "Cost at list price": expect.stringMatching(/^US\$0\.\d\d$/) });
});

test("one that was broken off says so and leads to the one that took it up again, or says that none did", async () => {
  const { passes } = await sample(), broke = passes({ outcome: "failed", kind: "reflection" }, null).items[0]!;
  await at(`pass-${broke.id}`);
  expect([head()[0], head()[2], main().querySelector(".log-more")!.textContent]).toEqual([expect.stringMatching(/^Interrupted when Nora restarted\. Picked up again at \d\d:\d\d\.$/), "Failed: Nora restarted", "She was looking back at 12 new messages and 1 post. Checked her memory."]);
  expect([main().querySelector(".told .cp-go")!.getAttribute("href"), main().querySelector(".log-more ~ p .cp-go")]).toEqual([`/panel/audit-log/pass-${encodeURIComponent(broke.taken_up_again!.id)}`, null]);
  expect(steps().map((s) => s.says[0])).toEqual(["Checked her memory, 4 times", "Thought 3 times"].sort((a) => (a.startsWith("Thought") ? -1 : 1)));
  await gone();
  await answering((real) => ({ pass: (id: string) => { const of = real.pass(id); return of && { ...of, taken_up_again: null }; } }));
  await at(`pass-${broke.id}`);
  expect([head()[0], facts()["Picked up again"]]).toEqual(["Interrupted when Nora restarted. No sign that it was picked up again.", "No sign of it"]);
});

test("one that failed says why, for how long no model answered, and what somebody can do about it", async () => {
  const { passes } = await sample(), failed = passes({ outcome: "failed", kind: "answer" }, null).items[0]!;
  await at(`pass-${failed.id}`);
  expect([head()[0], head()[2]]).toEqual(["Didn't answer a message.", expect.stringMatching(/^Failed: no answer from the model for [\d.]+ sec$/)]);
  expect(main().querySelector(".log-more ~ p .cp-go")!.getAttribute("href")).toBe("/panel/connections");
  expect([steps()[0]!.says[0], main().querySelector(".log-steps > li > .st")!.textContent, facts().Cost ?? facts()["Cost at list price"], facts().Sent, facts()["Picked up again"]]).toEqual(["Thought 2 times", "No answer in time", "Not known", "Nothing", "No sign of it"]);
});

test("what it did besides sending stands with how it ended, what went elsewhere names no place, and a use that failed says how", async () => {
  const { passes } = await sample(), wrote = passes({}, null).items.find((x) => x.tools.includes("document_revise"))!;
  await answering((real) => ({ pass: (id: string) => { const of = real.pass(id); return of && { ...of, acts: [...of.acts, { at: of.began_at, act: "outside_tool" as const, state: "uncertain" as const }, { at: of.began_at, act: "helper" as const, state: "failed" as const }], uses: [...of.uses,
    { at: of.began_at, tool: "weather_of_somebody", kind: null, does: null, state: "failed" as const, seconds: null, result_size: null, error: "timeout" as const }, { at: of.began_at, tool: "graph_read", kind: "memory" as const, does: "looks" as const, state: "done" as const, seconds: 0.2, result_size: { unit: "things" as const, amount: 0 }, error: null }] }; } }));
  await at(`pass-${wrote.id}`);
  expect(facts()).toMatchObject({ "What was new": "3 new messages", "Also did": "Wrote in a document Done Used a tool of another service Not known Put a helper to work Failed", Sent: "Sent a message on Telegram ArrivedSent a message elsewhere Didn't arrive" });
  const uses = steps().flatMap((s) => s.uses.map((u) => [s.says[0], ...u]));
  expect(uses).toContainEqual(["Used another tool", "weather_of_somebody", "at the start", "No answer in time"]);
  // That nothing was found is an answer, and one that says how much: none.
  expect(uses).toContainEqual(["Checked her memory", "graph_read", "at the start, 0 results", "Done"]);
});

test("what is not known of a pass is said, and never told as none", async () => {
  await answering((real) => ({ pass: (id: string) => { const of = real.pass(id); return of && { ...of, outcome: "unknown" as const, sent: null, took_up: null }; } }));
  await at(`pass-${first}`);
  expect([head()[0], head()[2], facts()["What was new"]]).toEqual(["Started on a message. How it ended isn't known.", "Not known", "Not known"]);
});

test("whatever word of Nora's this version doesn't know is told as that on the page of one too, with no code name and nothing told as done", async () => {
  const { passes } = await sample(), wrote = passes({}, null).items.find((x) => x.tools.includes("document_revise"))!, of = "comet" as never;
  await answering((real) => ({ pass: (id: string) => { const all = real.pass(id)!; return { ...all, sendings: [{ at: all.began_at, platform: null, verdict: of }], acts: [{ at: all.began_at, act: of, state: of }], calls: all.calls.map((c) => ({ ...c, outcome: of })), uses: [
    { at: all.began_at, tool: "one", kind: of, does: of, state: of, seconds: null, result_size: { unit: of, amount: 7 }, error: null }, { at: all.began_at, tool: "two", kind: of, does: "looks" as const, state: "failed" as const, seconds: null, result_size: null, error: of }] }; } }));
  await at(`pass-${wrote.id}`);
  expect([facts()["Also did"], facts().Sent]).toEqual(["Something this version has no name for Not known", "Sent a message elsewhere Not known"]);
  expect(steps().flatMap((s) => s.uses.map((u) => [s.says[0], ...u]))).toEqual([["Used another tool", "one", "at the start", "Not known"], ["Checked something else", "two", "at the start", "Failed"]]);
  expect([main().querySelector(".log-steps > li > .st")!.textContent, main().textContent!.includes("comet")]).toEqual(["Not known", false]);
  await gone();
  vi.resetModules();
  await open("audit-log", { item: "change-x", real: ofConnection({ change: "comet", name: null, field: "comet" }) });
  expect([head()[0], head()[2], now(), facts(), main().textContent!.includes("comet")]).toEqual(["Changed something that this version has no name for.", "Not known", undefined, { "What changed": "Something this version has no name for" }, false]);
});

test("a pass that called no model has no line for models, and one model that two answered for is told twice without a fault", async () => {
  const faults = vi.spyOn(console, "error"), { passes } = await sample(), { id } = passes({}, null).items[0]!, model = { name: "talker", served_model: "talker-1", calls: 1, input_tokens: 10, output_tokens: 1 };
  await answering((real) => ({ pass: (of: string) => ({ ...real.pass(of)!, models: of === id ? [] : [model, { ...model, served_model: "talker-2" }], looks: [{ kind: "web" as const, count: 1 }, { kind: "comet" as never, count: 1 }, { kind: "stars" as never, count: 2 }] }) }));
  await at(`pass-${id}`);
  expect([facts().Models, facts().Checked]).toEqual([undefined, "the web, oncesomething else, 3 times"]);
  await gone();
  await at(`pass-${passes({}, null).items[1]!.id}`);
  expect(facts().Models).toContain("talker answered by talker-1 1 call, 10 in, 1 outtalker answered by talker-2");
  expect(faults.mock.calls.filter(([said]) => String(said).includes("key"))).toEqual([]);
});

test("whoever may manage her settings alone is led to no connection that they could do nothing about", async () => {
  const { passes } = await sample(), failed = passes({ outcome: "failed", kind: "answer" }, null).items[0]!;
  await open("audit-log", { item: `pass-${failed.id}`, places: (all) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_settings"] as never } : { ...x, actions: [] as never })) });
  expect([head()[0], main().querySelector(".log-more ~ p .cp-go")]).toEqual(["Didn't answer a message.", null]);
});

test("its parts are what the whole says, and a call without an answer has nothing counted that nobody told", async () => {
  const { pass, passes } = await sample();
  for (const { id, models, looks, tools } of passes({}, null).items) {
    const { calls, uses } = pass(id)!, sum = (what: "input_tokens" | "output_tokens") => (calls.some((c) => c[what] === null) ? null : calls.reduce((n, c) => n + c[what]!, 0));
    expect([id, calls.length, sum("input_tokens"), sum("output_tokens")]).toEqual([id, models[0]!.calls, models[0]!.input_tokens, models[0]!.output_tokens]);
    expect([id, new Set(uses.map((u) => u.tool)), uses.filter((u) => u.does === "looks").length]).toEqual([id, new Set(tools), looks.reduce((n, x) => n + x.count, 0)]);
  }
});

test.each<[string, string, Record<string, string>, string | undefined]>([
  [changeId(1), "Set “Effort” from Low (the default) to Medium.", {}, "/panel/behaviour/reasoning-effort"],
  [changeId(3), "Theo now looks after Book circle.", {}, "/panel/people/person-theo"],
  [changeId(4), "Updated Nora from 8.0.31 to 8.1.0.", {}, "/panel/instance"],
  [changeId(6), "Added the room “#lifts”.", {}, "/panel/rooms/room-crag-lifts"],
  [changeId(7), "Replaced the key for Google Maps.", {}, "/panel/connections/google-maps"],
])("the change %s tells what it was, and leads to how that is now", async (id, what, told, to) => {
  await open("audit-log", { item: `change-${id}` });
  expect([head()[0], facts(), now()]).toEqual([what, told, to]);
});

test("one that failed says why, and a changed room which part of it, but not what somebody wrote there", async () => {
  await open("audit-log", { item: `change-${changeId(8)}` });
  expect([head()[0], head()[2], now()]).toEqual(["Couldn't replace the key for Google Maps.", "Failed: Google Maps doesn't take it. It was removed.", "/panel/connections/google-maps"]);
  await gone();
  const { changeResource } = await import("../api/sample/registry"), { resourceList } = await import("../api/sample/manage"), { changesMade } = await import("../api/sample/record"), room = resourceList().payload!.items.find((x) => x.id === "room-crag-lifts")!;
  const { reason } = changeResource({ kind: "change_resource", subject: room.id, revision: room.revision!, set: { purpose: "a line of somebody" } });
  await open("audit-log", { item: `change-${changesMade()[0]!.id}` });
  expect([reason ?? null, facts()["What changed"], main().textContent!.includes("a line of somebody"), JSON.stringify(changesMade()[0]).includes("a line of somebody")]).toEqual([null, "What it is for", false, false]);
});

test("where what was changed is not there any more, or its page is not theirs, nothing leads there", async () => {
  await open("audit-log", { item: `change-${changeId(6)}`, places: (all) => all.filter((x) => x.id !== "room-crag-lifts") });
  expect([head()[0], now()]).toEqual(["Added the room “#lifts”.", undefined]);
});

test("an address of something that is on no record says so", async () => {
  for (const item of ["pass-nothing", "change-nothing", "nothing"]) {
    await open("audit-log", { item });
    expect(main().textContent).toContain("There is no such record.");
    await gone();
  }
});

test("one that the list has already stands at once while all of it is read, and stays with a word where that can't be", async () => {
  const real = (url: URL) => (url.pathname === `/v1/management/passes/${encodeURIComponent(first)}` ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null);
  await open("audit-log", { item: `pass-${first}`, real });
  expect([main().querySelector(".log-fold"), main().querySelector(".note.bad")!.textContent]).toEqual([null, expect.stringContaining("can't be read right now")]);
  await gone();
  const { client } = await open("audit-log", { real });
  await gone();
  await open("audit-log", { item: `pass-${first}`, real, read: client });
  await sees(() => expect([head(), facts()["What was new"], facts().Sent, main().querySelector(".log-fold"), main().querySelector(".note.bad")?.textContent]).toEqual([["Answered a message.", expect.stringContaining("Friends"), "Arrived"], "1 new message", undefined, null, expect.stringContaining("What it did one after the other can't be read right now")]));
});

test("a change that the list has stands with a word where it can't be read again", async () => {
  const real = (url: URL) => (url.pathname === `/v1/management/configuration-changes/${changeId(1)}` ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null), { client } = await open("audit-log", { real });
  await gone();
  await open("audit-log", { item: `change-${changeId(1)}`, real, read: client });
  await sees(() => expect([head()[0], main().querySelector(".note.bad")?.textContent]).toEqual(["Set “Effort” from Low (the default) to Medium.", expect.stringContaining("can't be read right now")]));
});

test("what she did and what was changed are asked for one at a time by their own ids, by the right to her settings alone", async () => {
  const asked: string[] = [], real = (url: URL) => { asked.push(url.pathname); return null; };
  await at(`pass-${first}`, { real });
  expect([asked.includes(`/v1/management/passes/${encodeURIComponent(first)}`), asked.includes("/v1/management/passes"), steps().length]).toEqual([true, false, 3]);
  await gone();
  await open("audit-log", { item: `change-${changeId(1)}`, real });
  expect([asked.includes(`/v1/management/configuration-changes/${changeId(1)}`), head()[0]]).toEqual([true, "Set “Effort” from Low (the default) to Medium."]);
  const { sampleFetch } = await import("../api/sample/fetch"), { standing } = await import("../api/sample/manage"), all = standing.places();
  vi.spyOn(standing, "places").mockImplementation(() => all.map((x) => ({ ...x, actions: x.actions.filter((a) => a !== "manage_settings") })));
  for (const path of [`passes/${encodeURIComponent(first)}`, `configuration-changes/${changeId(1)}`, "prices"]) expect([path, (await (await sampleFetch(new Request(`http://nora.test/v1/management/${path}`))).json() as { outcome: string }).outcome]).toEqual([path, "nothing_found"]);
});

/** One change of a connection, as Nora tells it. */
const ofConnection = (more: object) => (url: URL) => (url.pathname.endsWith("/configuration-changes/x") ? new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { id: "x", change: "credential_given", subject: "telegram", name: "Telegram", before: null, after: null, at: "2026-12-20T08:00:00Z", by: { id: "person-theo", name: "Theo" }, outcome: "done", reason: null, ...more } })) : null);

test("a change of a connection says what was done with which, how it ended and why, and leads to it", async () => {
  for (const [more, says] of [
    [{}, ["Added a key for Telegram.", "Done"]], [{ change: "credential_replaced", outcome: "running" }, ["Started to replace the key for Telegram.", "Under way"]], [{ change: "connected" }, ["Connected Telegram.", "Done"]],
    [{ change: "paused" }, ["Paused Telegram.", "Done"]], [{ change: "resumed" }, ["Resumed Telegram.", "Done"]], [{ change: "disconnected" }, ["Disconnected Telegram.", "Done"]],
    [{ outcome: "failed", reason: "no_answer" }, ["Couldn't add a key for Telegram.", "Failed: Telegram didn't answer, so nothing was changed."]],
    // What to do about it now is said with the connection, for this was some time ago.
    [{ change: "connected", outcome: "failed", reason: "stale_revision" }, ["Couldn't connect Telegram.", "Failed: Somebody else had changed this connection meanwhile, so nothing was changed."]],
    [{ change: "disconnected", outcome: "failed", reason: "a_later_word" }, ["Couldn't disconnect Telegram.", "Failed: It didn't work out, and nothing was changed."]],
  ] as const) {
    await open("audit-log", { item: "change-x", real: ofConnection(more) });
    expect([head()[0], head()[2], now(), facts()]).toEqual([...says, "/panel/connections/telegram", {}]);
    await gone();
  }
});

test("an entry of which there is no more to tell has no empty frame for it", async () => {
  await open("audit-log", { item: `change-${changeId(7)}`, phone: true });
  expect([head()[0], main().querySelector("dl")]).toEqual(["Replaced the key for Google Maps.", null]);
});

test("a setting that this release has no more is told without its internal name, and nothing leads there", async () => {
  await open("audit-log", { item: "change-x", real: ofConnection({ change: "setting", subject: "llm.of_old", name: null, before: "a", after: "b" }) });
  expect([head()[0], now(), main().textContent!.includes("of_old")]).toEqual(["Changed something that this version has no name for.", undefined, false]);
});

test("a provider without a name of its own is called by what it is, and one that her settings have no more by its name in them", async () => {
  await open("audit-log", { item: "change-x", real: ofConnection({ subject: "models", name: "models", outcome: "failed", reason: "turned_away" }) });
  expect([head()[0], head()[2]]).toEqual(["Couldn't add a key for Model provider.", "Failed: Model provider doesn't take it. It was removed."]);
  await gone();
  await open("audit-log", { item: "change-x", real: ofConnection({ subject: "models.older", name: null }) });
  expect(head()[0]).toBe("Added a key for older.");
});

test("the address of something she did is on no record for whoever may manage her connections alone, and is not asked for", async () => {
  const asked: string[] = [], keys = (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x));
  await open("audit-log", { item: `pass-${first}`, places: keys, real: (url) => { asked.push(url.pathname); return null; } });
  expect([main().textContent!.includes("There is no such record."), asked.filter((path) => path.includes("passes"))]).toEqual([true, []]);
  await gone();
  await open("audit-log", { item: `change-${changeId(1)}`, places: keys });
  expect(main().textContent).toContain("There is no such record.");
  await gone();
  await open("audit-log", { item: `change-${changeId(7)}`, places: keys });
  expect(head()[0]).toBe("Replaced the key for Google Maps.");
});
