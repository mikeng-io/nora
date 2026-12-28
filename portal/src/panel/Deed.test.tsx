import { expect, test } from "vitest";
import { answering, gone, main, open, press, rows, sees } from "./inTest";

const steps = () => [...main().querySelectorAll(".cp-order > li")].map((li) => [...li.children].map((c) => c.textContent).filter(Boolean));
const facts = () => Object.fromEntries([...main().querySelectorAll(".told > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent]));
const head = () => [main().querySelector("h1")!.textContent, main().querySelector(".top .soft")!.textContent, main().querySelector(".top .st")?.textContent];
const now = () => main().querySelector(".cp-back-to ~ p .cp-go")?.getAttribute("href");
const sample = () => import("../api/sample/panel");
/** Nora herself, who has no route for one of them. */
const real = () => null;

test("a pass leads to an address of its own, with each thing that it did in its order and what its calls cost", async () => {
  await open("activity");
  await press(rows()[0]);
  await sees(() => expect(main().querySelector(".cp-all a")).not.toBeNull());
  expect(main().querySelector(".cp-all a")!.getAttribute("href")).toBe("/panel/activity/pass-0-0");
  await gone();
  await open("activity", { item: "pass-0-0" });
  expect(head()).toEqual(["Answer", expect.stringMatching(/^Friends, .+, \d\d:\d\d$/), "Sent"]);
  expect(steps().map(([, what]) => what)).toEqual(["Answering people talker-large-1209", "Used Places", "Answering people talker-large-1209", "Sent a message on Telegram"]);
  expect([steps()[0]![0], steps()[0]!.slice(2), steps().at(-1)!.at(-1)]).toEqual(["at the start", [expect.stringMatching(/ sec, [\d.]+K in, 110 out$/), "Done"], "Sent"]);
  expect(facts()).toEqual({ "Woken by": "A message to her", Took: "6.2 sec", Models: "talker-large answered by talker-large-1209 2 calls, 14.1K in, 220 out", "Cost at list price": expect.stringMatching(/^US\$0\.\d\d$/), Tools: "Places", "What she sent": "Sent", "What she wrote down": "Nothing that is still held" });
});

test("what it did besides sending stands among the rest with how it ended, what went elsewhere names no place, and of what it wrote down only how much is told", async () => {
  const { pass, passes } = await sample(), wrote = passes({}, null).items.find((x) => x.tools.includes("Documents"))!, thought = passes({ kind: "reflection" }, null).items[0]!;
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
  ["c1", "Changed a setting: Effort", { "From and to": "Default to Medium" }, "/panel/behaviour/llm.reasoning_effort"],
  ["c3", "Theo now looks after Book circle", { Group: "Book circle" }, "/panel/people"],
  ["c4", "New version", { "From and to": "8.0.31 to 8.1.0" }, "/panel/instance"],
  ["c6", "Added a room: #lifts", { Group: "Friends" }, "/panel/rooms/room-crag-lifts"],
  ["c7", "Replaced a key: Google Maps", {}, "/panel/connections/google_maps"],
])("the change %s tells what it was, and leads to how that is now", async (id, what, told, to) => {
  await open("activity", { item: `change-${id}` });
  expect([head()[0], facts(), now()]).toEqual([what, told, to]);
});

test("one that failed says why, and a changed room which part of it, but not what somebody wrote there", async () => {
  await open("activity", { item: "change-c8" });
  expect([head()[2], main().querySelector(".note")!.textContent]).toEqual(["Failed", "Google Maps doesn't take it. It was removed."]);
  await gone();
  const { changeResource } = await import("../api/sample/registry"), { resourceList } = await import("../api/sample/manage"), { changesMade } = await import("../api/sample/record"), room = resourceList().payload!.items.find((x) => x.id === "room-crag-lifts")!;
  const { reason } = changeResource({ kind: "change_resource", subject: room.id, revision: room.revision!, set: { purpose: "a line of somebody" } });
  await open("activity", { item: `change-${changesMade()[0]!.id}` });
  expect([reason ?? null, facts()["What of it"], main().textContent!.includes("a line of somebody"), JSON.stringify(changesMade()[0]).includes("a line of somebody")]).toEqual([null, "What it is for", false, false]);
});

test("where what was changed is not there any more, or its page is not theirs, nothing leads there", async () => {
  await open("activity", { item: "change-c6", places: (all) => all.filter((x) => x.id !== "room-crag-lifts") });
  expect([head()[0], now()]).toEqual(["Added a room: #lifts", undefined]);
});

test("an address of something that is on no record says so", async () => {
  for (const item of ["pass-nothing", "change-nothing", "nothing"]) {
    await open("activity", { item });
    expect(main().textContent).toContain("There is no such record.");
    await gone();
  }
});

test("a Nora without a route for one tells what the list tells of it, also to whoever comes to its address first, and says what she can't", async () => {
  await open("activity", { item: "pass-0-0", real });
  await sees(() => expect(head()).toEqual(["Answer", expect.stringContaining("Friends"), "Sent"]));
  expect([facts()["Woken by"], facts().Cost, steps(), main().querySelector(".unserved")!.textContent]).toEqual(["A message to her", undefined, [], expect.stringContaining("What it did one after the other can't be shown here yet.")]);
  await gone();
  await open("activity", { item: "change-c1", real });
  await sees(() => expect(head()[0]).toContain("Effort"));
});

test("what doesn't stand first in that list either can't be shown by such a Nora, and that is said only once it was looked for", async () => {
  const seen: string[] = [], watch = new MutationObserver(() => void seen.push(document.querySelector("main")?.textContent ?? ""));
  let looked = 0;
  watch.observe(document.body, { childList: true, subtree: true, characterData: true });
  await open("activity", { item: "pass-nothing", real: (url) => { if (url.pathname === "/v1/management/passes") looked = seen.length; return null; } });
  await sees(() => expect(main().textContent).toContain("What she did can't be shown here yet."));
  watch.disconnect();
  expect([looked > 0, seen.slice(0, looked).some((text) => text.includes("can't be shown here yet"))]).toEqual([true, false]);
});
