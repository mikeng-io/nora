import { act } from "react";
import { describe, expect, onTestFinished, test, vi } from "vitest";
import type { Connection, Standing, Step } from "../api/panel";
import type { HealthPart, HerState } from "../status/vitals";
import { howSheIs } from "./how";
import { answering, button, card, figure, figureOf, gone, main, open, press, sees, standing } from "./inTest";

/* the sentence at the top */

const KINDS: Partial<Record<string, Connection["kind"]>> = { models: "models", maps: "maps", life360: "positions" };
const PART: Partial<Record<string, string>> = { signal: "platform.signal", telegram: "platform.telegram", models: "model", life360: "positions" };
const ways = (states: Record<string, Standing>) => Object.entries({ signal: "connected", telegram: "connected", models: "connected", maps: "connected", life360: "connected", ...states }).map(([id, state]) => ({ id, kind: KINDS[id] ?? "chat", name: id, state, health_part: PART[id] ?? null })) as unknown as Connection[];
type Is = HealthPart["state"] | [state: HealthPart["state"], reason: HealthPart["reason"]];
const parts = (states: Record<string, Is>) => Object.entries({ messages: "ok", model: "ok", positions: "ok", files: "ok", computer: "ok", "platform.signal": "ok", ...states }).map(([id, is]) => { const [state, reason = null] = [is].flat(); return { id, state, reason, since: null, last_event_at: null, first_recorded_at: null }; }) as HealthPart[];
const steps = (states: Partial<Record<Step["id"], Step["state"]>>) => Object.entries({ model: "done", group: "done", ...states }).map(([id, state]) => ({ id, state })) as Step[];
type Case = { her?: HerState | "unserved"; w?: Record<string, Standing> | null; h?: Record<string, Is> | null; s?: Partial<Record<Step["id"], Step["state"]>> | null; theirs?: boolean; old?: boolean };
const YET: Case & { h: Record<string, Is>; w: Record<string, Standing> } = { her: "fresh", h: { model: ["unknown", "not_asked"] }, w: { models: "yet" } }, UNREAD = "Whether anything needs you can't be told right now.";
const ANSWERS = "Nora answers people.", FRESH = "Nora takes messages. Whether she can answer shows with the next one.";
test.each<[what: string, is: Case, says: string | null, mark: string, rows: number]>([
  ["all is well", {}, "Nora is well. Nothing needs you.", "ok", 0],
  ["what was paused or never set up is as somebody wants it", { w: { signal: "paused", maps: "not_set_up" } }, "Nora is well. Nothing needs you.", "ok", 0],
  ["she gives no answer, whatever else is so", { her: "silent", w: { signal: "needs_you" }, s: { model: "open" } }, "Nora gives no answer right now.", "bad", 2],
  ["nobody has chosen a model", { her: "unavailable", h: { model: ["unavailable", "no_model"] }, s: { model: "open" } }, "Nora can't answer anybody yet. Nobody has chosen a model for her.", "bad", 1],
  ["nobody has chosen a model, and the steps can't be read", { her: "unavailable", h: { model: ["unavailable", "no_model"] }, s: null }, "Nora can't answer anybody yet. Nobody has chosen a model for her.", "bad", 0],
  ["there is a model and no key for it", { her: "unavailable", h: { model: "unavailable" }, w: { models: "no_key" }, s: { model: "open" } }, "Nora can't answer anybody right now.", "bad", 2],
  ["the key of her model is paused", { her: "unavailable", h: { model: "unavailable" }, w: { models: "paused" }, s: { model: "open" } }, "Nora can't answer anybody right now.", "bad", 2],
  ["there is no key for her model, for somebody who can't see the accounts", { her: "unavailable", h: { model: "unavailable" }, w: null, theirs: false, s: { model: "open" } }, "Nora can't answer anybody yet. Her set-up isn't finished.", "open", 1],
  ["she was given another key after one was refused", { ...YET, w: { models: "connecting" } }, `${FRESH} Model provider is still connecting.`, "slow", 0],
  ["there is no group yet, and somebody put that aside", { s: { group: "aside" } }, "Nora can't answer anybody yet. Her set-up isn't finished.", "open", 1],
  ["a step that she can do without was put aside", { s: { room: "aside" } }, "Nora is well. Nothing needs you.", "ok", 0],
  ["her work on messages is down", { her: "unavailable", h: { messages: "unavailable" } }, "Nora can't answer anybody right now.", "bad", 1],
  ["the key of her models is refused, though her model was well when it was last looked at", { w: { models: "needs_you" } }, "Nora can't answer anybody right now.", "bad", 1],
  ["nobody can say whether she can answer", { her: "unknown", h: null }, "Whether Nora can answer people can't be told right now.", "unknown", 0],
  ["her model is asked again with a new key", { her: "unavailable", w: { models: "connecting" }, h: { model: "unavailable" } }, "Nora can't answer anybody right now. Model provider is still connecting.", "bad", 0],
  ["nothing watches what is set up at the host", { w: { maps: "unwatched" } }, "Nora is well. Nothing needs you.", "ok", 0],
  ["what watches one can't tell of it", { w: { life360: "unknown" }, h: { positions: "unknown" } }, `${ANSWERS} How life360 stands isn't known.`, "unknown", 0],
  ["nobody has had an answer yet since she started", YET, FRESH, "open", 0],
  ["nobody has had one yet, and a step is left", { ...YET, s: { own_account: "open" } }, `${FRESH} Her set-up isn't finished.`, "open", 1],
  ["nobody has had one yet, one part is slow and a connection is on its way", { ...YET, h: { ...YET.h, files: "degraded" }, w: { ...YET.w, signal: "connecting" } }, `${FRESH} File storage is slow. Signal is still connecting.`, "slow", 0],
  ["nobody has had one yet, and a part can't be checked", { ...YET, h: { ...YET.h, computer: "unknown" } }, `${FRESH} Her computer can't be checked.`, "unknown", 0],
  ["nobody has had one yet, and the connections could not be read", { ...YET, w: null }, `${FRESH} ${UNREAD}`, "unknown", 0],
  ["nobody has had one yet, and the steps could not be read", { ...YET, s: null }, `${FRESH} ${UNREAD}`, "unknown", 0],
  ["nobody has had one yet, and a key is missing", { ...YET, w: { ...YET.w, maps: "no_key" } }, "Nora takes messages. 1 thing needs you.", "bad", 1],
  ["nobody has had one yet, and nobody can write to her", { ...YET, w: { ...YET.w, signal: "needs_you", telegram: "paused" } }, "Nobody can reach Nora in a chat right now.", "bad", 1],
  ["every chat account was signed out", { w: { signal: "needs_you", telegram: "not_working" } }, "Nobody can reach Nora in a chat right now.", "bad", 2],
  ["all but one that somebody paused were signed out", { w: { signal: "needs_you", telegram: "paused" } }, "Nobody can reach Nora in a chat right now.", "bad", 1],
  ["every chat is down", { w: { signal: "not_working", telegram: "paused" }, h: { "platform.signal": "unavailable" } }, "Nobody can reach Nora in a chat right now.", "bad", 1],
  ["one is down and the other was signed out", { w: { signal: "not_working", telegram: "needs_you" }, h: { "platform.signal": "unavailable" } }, "Nobody can reach Nora in a chat right now.", "bad", 2],
  ["every chat is down, for somebody who can't see the accounts", { w: null, theirs: false, h: { "platform.signal": "unavailable" } }, "Nobody can reach Nora in a chat right now.", "bad", 1],
  ["one of two chat accounts was signed out", { w: { signal: "needs_you" } }, `${ANSWERS} 1 thing needs you.`, "bad", 1],
  ["a step that is left is one of the things that are counted", { w: { signal: "needs_you" }, s: { own_account: "open", room: "open" } }, `${ANSWERS} 2 things need you.`, "bad", 2],
  ["where people are is down, beside another connection that is", { w: { maps: "needs_you", life360: "not_working" }, h: { positions: "unavailable" } }, `${ANSWERS} 2 things need you.`, "bad", 2],
  ["where people are is down because its account was turned away", { w: { life360: "needs_you" }, h: { positions: "unavailable" } }, `${ANSWERS} 1 thing needs you.`, "bad", 1],
  ["what is being tried again was down before", { w: { life360: "connecting" }, h: { positions: "unavailable" } }, `${ANSWERS} life360 is still connecting.`, "slow", 0],
  ["the only chat is being tried again and was down before", { w: { signal: "connecting", telegram: "paused" }, h: { "platform.signal": "unavailable" } }, `${ANSWERS} Signal is still connecting.`, "slow", 0],
  ["one part is slow", { h: { files: "degraded" } }, `${ANSWERS} File storage is slow.`, "slow", 0],
  ["one is slow and one can't be checked", { h: { files: "degraded", computer: "unknown" } }, `${ANSWERS} File storage is slow. Her computer can't be checked.`, "slow", 0],
  ["one can't be checked", { h: { computer: "unknown" } }, `${ANSWERS} Her computer can't be checked.`, "unknown", 0],
  ["a connection is on its way", { w: { signal: "connecting" } }, `${ANSWERS} Signal is still connecting.`, "slow", 0],
  ["a step is left and nothing else", { s: { own_account: "open" } }, `${ANSWERS} Her set-up isn't finished.`, "open", 1],
  ["the steps could not be read", { s: null }, `${ANSWERS} Whether anything needs you can't be told right now.`, "unknown", 0],
  ["the connections could not be read", { w: null }, `${ANSWERS} Whether anything needs you can't be told right now.`, "unknown", 0],
  ["what is known of them is old, and one of them was out then", { w: { signal: "needs_you" }, old: true }, `${ANSWERS} 1 thing needs you.`, "bad", 1],
  ["what is known is old", { old: true }, `${ANSWERS} Whether anything needs you can't be told right now.`, "unknown", 0],
  ["no route tells whether she can answer", { her: "unserved", h: null, w: { signal: "needs_you" } }, null, "unknown", 1],
  ["the connections are not theirs to see", { w: null, theirs: false }, "Nora is well. Nothing that you can see here needs you.", "ok", 0],
])("how she is, where %s", (_what, { her = "awake", w = {}, h = {}, s = {}, theirs = true, old = false }, says, mark, rows) => {
  const how = howSheIs({ her, parts: h && parts(h), ways: w && ways(w), theirs, steps: s && steps(s), old });
  expect([how.says, how.mark, how.down.length + how.out.length + (how.left.length ? 1 : 0)]).toEqual([says, mark, rows]);
  // The number in it is the number of rows below it.
  const told = /(\d+) things? needs?/.exec(how.says ?? "")?.[1];
  if (told) expect(Number(told)).toBe(rows);
});

/* the page */
/** The rows of the table that has this caption. */
const rowsOf = (name: string) => [...main().querySelectorAll("table")].filter((t) => t.caption?.textContent === name).flatMap((t) => [...t.querySelectorAll("tbody tr")]);

test("a Nora of the first release, who has no route for the steps and the connections by themselves, says how she is all the same", async () => {
  const { demo } = await import("../api/demo");
  demo.first.set(true);
  await open("overview", { until: ".cp-figures .cp-change" });
  expect([how(), needs()]).toEqual([["Nora answers people. 1 thing needs you.", "bad"], ["WhatsApp needs you."]]);
  expect([...main().querySelectorAll(".cp-dash h2")].map((h) => h.textContent)).toEqual(["Connections", "Health", "How busy she was, and what it took", "What she did", "When she is busy", "What it went to", "Groups", "Last changes"]);
  expect(main().querySelector(".unserved, .note")).toBeNull();
  await gone();
  (await import("../api/sample/state")).sampleState.linkedAgain = true;
  await open("overview", { until: ".cp-figures .cp-change" });
  expect(how()).toEqual(["Nora answers people. File storage is slow. Her computer can't be checked.", "soft"]);
});

test("days that were asked for after others failed are waited for, and not said to have failed", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { if (of[0] === 14) throw new Error("no line"); return usage(...of); } }));
  await open("overview", { until: ".cp-when ~ .note.bad" });
  (await import("../api/demo")).demo.answers.set("late");
  await press(button(main(), "30 days"));
  expect([main().querySelectorAll("[data-slot=skeleton]").length > 1, main().querySelector(".cp-dash .note.bad"), main().textContent!.includes("Can't be read")]).toEqual([true, null, false]);
});

test("where only the days before have no price it is said, for the comparison is made with them", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), last = page.items.slice(-14).map((i) => i.value); return of[1] === "day" ? { ...page, items: page.items.map((i) => (last.includes(i.value) ? { ...i, calls_without_price: 0, calls_without_tokens: 0 } : i)) } : page; } }));
  await open("overview", { until: ".cp-figures .cp-change" });
  await sees(() => expect(figureOf("Cost at list price").textContent).toContain("Some of the days before is missing: calls without a price, or whose provider gave no numbers."));
});

/** The rows of the card on her health. */
const health = () => [...card("Health").querySelectorAll("li")].map((li) => li.textContent);
const needs = () => [...main().querySelectorAll(".cp-needs b")].map((b) => b.textContent);

const how = () => [main().querySelector(".cp-how")!.textContent, main().querySelector<HTMLElement>(".cp-how")!.dataset.mood];

test("the overview begins with how she is, and each thing that needs somebody is one way to where it is mended", async () => {
  await open("overview", { until: ".cp-lately li" });
  expect([how(), needs()]).toEqual([["Nora answers people. 2 things need you.", "bad"], ["WhatsApp needs you.", "Still to set up: Your own chat account."]]);
  expect([...main().querySelectorAll(".cp-needs a")].map((a) => [a.getAttribute("href"), a.textContent!.includes("Go to")])).toEqual([["/panel/connections/whatsapp", true], ["/panel/set-up", true]]);
  expect(main().querySelector(".cp-needs li:last-child")!.textContent).toContain("7 of 8 steps done");
});

test("that nothing needs somebody is said only when her parts, every connection and the steps were read and are as they should be", async () => {
  await standing({ exa: "not_set_up", signal: "paused" });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora is well. Nothing needs you.", "ok"], []]);
  await gone();
  await standing({ google_maps: "not_working", signal: "partly", discord: "unknown" });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora answers people. 1 thing needs you.", "bad"], ["Google Maps is down."]]);
});

test("while message handling is down it is said that she answers nobody, and never that nothing needs somebody", async () => {
  await standing({}, { parts: { messages: "unavailable" } });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora can't answer anybody right now.", "bad"], ["Message handling is down."]]);
  expect(main().querySelector(".cp-needs a")!.getAttribute("href")).toBe("/panel/health");
  await gone();
  await standing({}, { parts: { model: "unknown", messages: "unknown" } });
  await open("overview");
  expect(how()).toEqual(["Whether Nora can answer people can't be told right now.", "soft"]);
  await gone();
  await standing({}, { parts: { files: "degraded" } });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora answers people. File storage is slow.", "soft"], []]);
});

test("after a start in a quiet house nothing is said to be wrong, and nothing to work that has not shown it", async () => {
  await standing({ "models.openrouter": "unknown" }, { parts: { model: ["unknown", "not_asked"] } });
  await open("overview");
  expect([how(), needs()]).toEqual([[FRESH, "soft"], []]);
  const way = [...card("Connections").querySelectorAll("li")].find((li) => li.textContent!.includes("OpenRouter"))!;
  expect([way.querySelector(".st")!.textContent, way.querySelector(".st")!.className]).toEqual(["Not checked", "st soft"]);
  expect(health()).toContain("Her AI modelNot checked");
});

test("what is being tried is on its way, in the sentence as in its row, and is not down beside that", async () => {
  await standing({ life360: "connecting" }, { parts: { positions: "unavailable" } });
  await open("overview");
  const row = [...card("Connections").querySelectorAll("li")].find((li) => li.textContent!.includes("Life360"))!;
  expect([how(), needs(), row.querySelector(".st")!.textContent, health()]).toEqual([["Nora answers people. Life360 is still connecting.", "soft"], [], "Not checked, connecting", expect.arrayContaining(["LocationNot checked"])]);
});

test("what is down is down in both, with what that means, and is one row", async () => {
  await standing({ life360: "not_working" }, { parts: { positions: ["unavailable", "not_answering"] } });
  await open("overview");
  expect([how(), needs(), main().querySelector(".cp-needs .small")!.textContent, health()[0]]).toEqual([["Nora answers people. 1 thing needs you.", "bad"], ["Life360 is down."], "She doesn't know where anybody is now. It doesn't answer, so whoever runs Nora has to look at it.", "LocationDown"]);
});

test("an account that was signed out needs somebody in the same words by the connection, among her parts and on the page of them", async () => {
  await standing({ whatsapp: "needs_you" }, { parts: { "platform.whatsapp": ["unavailable", "signed_out"] } });
  await open("overview");
  const why = main().querySelector(".cp-needs .small")!.textContent!, way = [...card("Connections").querySelectorAll("li")].find((li) => li.textContent!.includes("WhatsApp"))!;
  expect([needs(), way.querySelector(".st")!.textContent, health()[0]]).toEqual([["WhatsApp needs you."], "Needs you", "WhatsAppNeeds you"]);
  await gone();
  await open("health");
  const row = main().querySelector('[data-part="platform.whatsapp"]')!;
  expect([main().querySelector("h2")!.textContent, row.querySelector(".how")!.textContent, row.querySelector(".says .small")!.textContent]).toEqual(["WhatsApp needs you.", expect.stringMatching(/^Needs you/), why]);
});

test("what nothing watches needs nobody, and its row says that nothing checks it", async () => {
  await standing({ tavily: "unwatched" });
  await open("overview");
  const row = [...card("Connections").querySelectorAll("li")].find((li) => li.textContent!.includes("Tavily"))!;
  expect([how(), needs(), row.querySelector(".st")!.textContent]).toEqual([["Nora is well. Nothing needs you.", "ok"], [], "Not checked"]);
});

test("a key of her model's provider that is turned away is why she can't answer, and is one row that leads to it", async () => {
  await standing({ "models.openrouter": "needs_you" }, { parts: { model: ["unavailable", "refused"] } });
  await open("overview");
  expect([how(), needs(), main().querySelector(".cp-needs .small")!.textContent, main().querySelector(".cp-needs a")!.getAttribute("href")]).toEqual([
    ["Nora can't answer anybody right now.", "bad"], ["OpenRouter: her key is refused."], "Whatever she hears, she can't answer. The provider turns her key away: the key is no longer valid, it may not be used for this, or the account has run out of credit.", "/panel/connections/openrouter",
  ]);
  expect(health()).toContain("Her AI modelNeeds you");
});

test("a model without a key, or whose key is paused, is one row that leads to where that is mended", async () => {
  const rows = () => [...main().querySelectorAll(".cp-needs a")].map((a) => [a.querySelector("b")!.textContent, a.querySelector(".small")!.textContent, a.getAttribute("href")]), CANT = "Whatever she hears, she can't answer.", at = "/panel/connections/openrouter", stand = () => [...card("Connections").querySelectorAll("li")].find((li) => li.textContent!.includes("OpenRouter"))!.querySelector(".st")!.textContent;
  const as = async (state: string) => {
    await standing({ whatsapp: "connected", "models.openrouter": state, "models.anthropic": "not_set_up" }, { parts: { model: "unavailable" } });
    await answering(({ connections, steps }) => ({
      connections: () => { const all = connections(); return { ...all, items: all.items.map((c) => (c.id === "models.openrouter" && state === "not_set_up" ? { ...c, credential: null } : c)) }; },
      steps: () => { const all = steps(); return { ...all, items: all.items.map((s) => (s.id === "model" ? { ...s, state: "open" } : s)) }; },
    }));
    await open("overview");
  };
  await as("not_set_up");
  expect([how(), rows()]).toEqual([["Nora can't answer anybody right now.", "bad"], [["OpenRouter has no key.", CANT, at]]]);
  expect([stand(), health()[0]]).toEqual(["Needs you", "Her AI modelNeeds you"]);
  await gone();
  await as("paused");
  expect([how(), rows()]).toEqual([["Nora can't answer anybody right now.", "bad"], [["OpenRouter: her key is paused.", `${CANT} She can again once somebody goes on with the key.`, at]]]);
  expect([stand(), health()[0]]).toEqual(["Needs you, paused", "Her AI modelNeeds you"]);
});

describe("while nobody has chosen a model", () => {
  const NONE = ["Nora can't answer anybody yet. Nobody has chosen a model for her.", "bad"], rows = () => [...main().querySelectorAll(".cp-needs a")].map((a) => [a.querySelector("b")!.textContent, a.getAttribute("href")]), note = () => main().querySelector(".cp-needs .small")!.textContent;
  /** Seen by whoever may do these alone on the instance, where she has the key of a provider or none. */
  const as = async (key: boolean, actions?: string[]) => {
    await standing({ whatsapp: "connected", "models.openrouter": key ? "connected" : "not_set_up", "models.anthropic": "not_set_up" }, { parts: { model: ["unavailable", "no_model"] } });
    await answering(({ connections, steps }) => ({
      connections: () => { const all = connections(); return { ...all, items: all.items.map((c) => (c.kind === "models" && !key ? { ...c, credential: null } : c)) }; },
      steps: () => { const all = steps(); return { ...all, items: all.items.map((s) => (s.id === "model" ? { ...s, state: "open" } : s)) }; },
    }));
    (await import("../api/sample/state")).sampleState.linkedAgain = true;
    await open("overview", actions && { places: (all) => all.map((x) => (x.kind === "instance" ? { ...x, actions: actions as never } : x)) });
  };
  test("it is said plainly, with one way to a model for whoever manages her keys and her settings", async () => {
    await as(false);
    expect([how(), rows(), note()]).toEqual([NONE, [["Choose a model for her.", "/panel/set-up/model"]], "It takes the key of a provider, and then one of its models."]);
    expect([...card("Health").querySelectorAll("li")].map((li) => li.textContent)).toContain("Her AI modelDown");
  });
  test("a key that she has already is not asked for again", async () => {
    await as(true);
    expect([how(), rows(), note()]).toEqual([NONE, [["Choose a model for her.", "/panel/set-up/model"]], "She has the key of a provider. What is left is to choose one of its models."]);
  });
  test("who manages her keys and not her settings can give the key", async () => {
    await as(false, ["manage_credentials"]);
    expect([how(), rows()]).toEqual([NONE, [["Give her the key of a provider.", "/panel/connections"]]]);
  });
  test("where there is a key, who can't choose the model is told the fact, and that the step is left", async () => {
    await as(true, ["manage_credentials"]);
    expect([how(), rows()]).toEqual([NONE, [["Still to set up: A model.", "/panel/set-up"]]]);
  });
  test("who doesn't manage her keys is told the fact, and that the step is left", async () => {
    await as(false, ["manage_settings"]);
    expect([how(), rows()]).toEqual([NONE, [["Still to set up: A model.", "/panel/set-up"]]]);
  });
});

test("each part that is not well says how it is itself, and one that can't be checked is not called slow", async () => {
  await standing({}, { parts: { files: "degraded", computer: "unknown" } });
  await open("overview");
  expect([...card("Health").querySelectorAll("li")].map((li) => li.textContent)).toEqual(["File storageSlow", "Her computerNot checked", "Hears and answersWorks", "Thinks and remembersWorks", "Lets people inWorks"]);
});

test("where the steps can't be read, that nothing needs somebody is not said", async () => {
  await standing({}, { steps: "unread" });
  await open("overview");
  expect([how(), main().textContent!.includes("The steps of the first set-up")]).toEqual([["Nora answers people. Whether anything needs you can't be told right now.", "soft"], true]);
  await gone();
  await open("set-up");
  expect(main().querySelector("h1")!.textContent).toBe("Set up");
});

test("a figure and what it is held against are both of full days, and it says so in words", async () => {
  const { counts } = await import("../api/sample/panel"), { days } = counts(14), sum = (some: typeof days) => some.reduce((n, d) => n + d.answered, 0), now = sum(days.slice(14, -1)), before = sum(days.slice(1, 14));
  await open("overview");
  expect(figure("Messages answered")).toEqual([String(now), `in 13 full days, ${before} in the 13 before${Math.round((now / before - 1) * 100)}% more`]);
  expect(figure("Time to answer")).toEqual(["6.3 sec", "7.1 sec in the 14 days before11% shorter"]);
  expect(figure("Cost at list price")[1]).toMatch(/^in 13 full days, US\$[\d.]+ in the 13 before\d+% (more|less)$/);
  expect(["Messages answered", "Time to answer", "Cost at list price"].map((n) => figureOf(n).querySelector("h3 a")!.getAttribute("href"))).toEqual(["/panel/audit-log", "/panel/audit-log", "/panel/usage"]);
  expect(main().querySelector(".cp-figures > p")!.textContent).toBe("Private rooms, and work for no single group, are in none of these figures.");
});

test("all of what she did and what it took is of the days that are chosen", async () => {
  await open("overview");
  const note = () => card("What it went to").querySelector("[data-slot=card-description]")!.textContent;
  expect(note()).toBe("Tokens in the last 14 days");
  await press(button(main(), "30 days"));
  await sees(() => expect([figure("Messages answered")[1], note(), rowsOf("What she did").length]).toEqual([expect.stringContaining("in 29 full days"), "Tokens in the last 30 days", 30]));
});

test("nothing is said to be more or less than days that were not recorded, and none of those is drawn as an idle one", async () => {
  await answering(({ counts, usage }) => ({
    counts: (n: 14 | 30) => ({ ...counts(n), days: counts(n).days.slice(-n - 3), middle_seconds_before: null }),
    usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), { days } = counts(14); return of[1] === "day" ? { ...page, items: page.items.filter((i) => i.value !== null && i.value >= days[20]!.date) } : page; },
  }));
  await open("overview");
  for (const name of ["Messages answered", "Time to answer", "Cost at list price"]) expect([name, figure(name)[1]]).toEqual([name, expect.stringMatching(/Nothing to compare with yet$/)]);
  await press(button(card("What she did"), "Cost"));
  await sees(() => expect(rowsOf("Cost at list price")).toHaveLength(8));
});

test("today is not over, and is called so", async () => {
  await open("overview");
  expect(rowsOf("What she did").at(-1)!.querySelector("th")!.textContent).toBe("Today, so far");
  // How a figure went ends with the last day that is over.
  expect(rowsOf("Messages answered")).toHaveLength(13);
});

test("every chart can be read as a table, and no drawing is read out", async () => {
  const { counts } = await import("../api/sample/panel"), { days, hours, units } = counts(14);
  // The library draws only where there is room, and there is none here by itself.
  const measured = vi.fn(() => new DOMRect(0, 0, 600, 280)), own = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = measured;
  onTestFinished(() => { Element.prototype.getBoundingClientRect = own; });
  await open("overview");
  const table = (name: string) => rowsOf(name).map((r) => [...r.querySelectorAll("td")].map((c) => Number(c.textContent)));
  const each = (c: (typeof days)[number] | (typeof units)[number]) => [c.answered, c.reflected, c.own, c.silent, c.failed];
  expect(table("What she did")).toEqual(days.slice(-14).map(each));
  expect(table("Groups")).toEqual(units.map(each));
  expect(table("When she is busy").map(([n]) => n)).toEqual(hours.map((h) => Math.round((10 * (h.answered + h.reflected + h.own + h.silent + h.failed)) / 14) / 10));
  await sees(() => expect(main().querySelectorAll("svg.recharts-surface").length).toBeGreaterThan(4));
  for (const svg of main().querySelectorAll("svg.recharts-surface")) expect(svg.closest("[aria-hidden=true]")).not.toBeNull();
  expect(main().querySelector(".cp-chart [tabindex='0']")).toBeNull();
});

test("while the page tells the time again its charts stand as they were drawn", async () => {
  const own = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 600, 280);
  onTestFinished(() => { Element.prototype.getBoundingClientRect = own; });
  await open("overview");
  const ages = () => [...card("Connections").querySelectorAll(".small")].map((x) => x.textContent).join(), drawn = () => [...main().querySelectorAll(".recharts-bar-rectangles > *, .recharts-area > *")];
  await sees(() => expect(drawn().length).toBeGreaterThan(4));
  const before = ages(), bars = drawn();
  // A minute of the sample passes, which takes some seconds.
  await sees(() => expect(ages()).not.toBe(before), 15_000);
  expect(bars.filter((b) => !b.isConnected)).toEqual([]);
});

/** Every notice of the page that something can't be read, without its button. */
const notices = () => [...main().querySelectorAll(".note.bad, .unserved")].map((n) => (n.querySelector("span") ?? n).textContent), LOST = "Can't be read";

test("what can't be read is said once above all that is made of it, and each of those says only that it is missing", async () => {
  await answering(() => ({ counts: () => { throw new TypeError("no line"); } }));
  await open("overview");
  expect(notices()).toEqual(["How much she did can't be read right now."]);
  expect([main().querySelector(".cp-when + .note.bad") !== null, ["Messages answered", "Time to answer"].map((name) => figureOf(name).textContent), ["What she did", "When she is busy", "Groups"].map((name) => card(name).textContent!.endsWith(LOST))]).toEqual([true, [`Messages answered${LOST}`, `Time to answer${LOST}`], [true, true, true]]);
  expect([figureOf("Cost at list price").querySelector(".cp-figure"), card("Connections").querySelector(".cp-list"), card("Last changes").querySelector("li")].every(Boolean)).toBe(true);
});

test("two reads that fail for one cause are one notice, and one try asks for both again", async () => {
  const counts = vi.fn(() => { throw new TypeError("no line"); }), usage = vi.fn(() => { throw new TypeError("no line"); });
  await answering(() => ({ counts, usage }));
  await open("overview");
  expect([notices(), main().textContent!.split(LOST).length - 1]).toEqual([["What she did and what it took can't be read right now."], 7]);
  const before = [counts, usage].map((read) => read.mock.calls.length);
  await press(button(main().querySelector(".cp-dash")!, "Try again"));
  await sees(() => expect([counts, usage].map((read, i) => read.mock.calls.length > before[i]!)).toEqual([true, true]));
});

test("a part that no route tells yet says so once", async () => {
  await open("overview", { real: (url) => (/\/management\/(passes|pass-counts|usage)$/.test(url.pathname) ? new Response(JSON.stringify({ error: "not_found" }), { status: 404 }) : null) });
  expect(notices()).toEqual(["What she did and what it took can't be shown here yet."]);
  expect(card("Connections").querySelectorAll(".cp-list li").length).toBeGreaterThan(2);
});


test("a read that failed and is tried again keeps the page and what was chosen on it", async () => {
  await answering(() => ({ connections: () => { throw new Error("no line"); } }));
  const { client } = await open("overview", { until: ".cp-when" });
  await press(button(main().querySelector(".cp-when")!, "30 days"));
  const seen: boolean[] = [], look = () => seen.push(!!main().querySelector(".cp-how") && !!main().querySelector(".note.bad")), watch = new MutationObserver(look);
  watch.observe(main(), { childList: true, subtree: true, attributes: true });
  await act(async () => { await client.refetchQueries({ queryKey: ["managed", "panel", "connections"] }); });
  watch.disconnect();
  look();
  expect([seen.every(Boolean), button(main().querySelector(".cp-when")!, "30 days")!.getAttribute("aria-pressed") ?? button(main().querySelector(".cp-when")!, "30 days")!.getAttribute("data-on")]).toEqual([true, expect.anything()]);
  expect(main().querySelector(".cp-figures")!.textContent).toMatch(/29 full days/);
});

test("Health names each part that is not well, also one that her connections tell of beside it", async () => {
  await open("overview");
  expect(health()).toEqual(["WhatsAppNeeds you", "File storageSlow", "Her computerNot checked", "Thinks and remembersWorks", "Lets people inWorks"]);
  const vital = await import("../api/sample/health"), read = vital.healthList();
  vi.doMock("../api/sample/health", () => ({ ...vital, healthList: () => ({ ...read, payload: { ...read.payload, items: read.payload!.items.map((x) => (x.id === "platform.signal" ? { ...x, state: "unavailable" } : x)) } }) }));
  vi.resetModules();
  await gone();
  await open("overview");
  expect(card("Health").textContent).toContain("SignalDown");
});

test("of a young record it is said how many days there are, and nothing is compared", async () => {
  const young = <T extends { date: string }>(days: T[]) => days.slice(-4);
  await answering(({ counts, usage }) => ({
    counts: (length: 14 | 30) => { const all = counts(length); return { ...all, days: young(all.days), middle_seconds_before: null }; },
    usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return of[1] === "day" ? { ...page, items: page.items.slice(-4) } : page; },
  }));
  await open("overview", { until: ".cp-figures .cp-change" });
  await sees(() => expect(figureOf("Cost at list price").querySelector(".cp-change")).not.toBeNull());
  expect(["Messages answered", "Cost at list price"].map((name) => figureOf(name).querySelector(".cp-change")!.textContent)).toEqual(Array(2).fill("in 3 full daysNothing to compare with yet"));
});

test("on the first day there is no full one, and no number is made of that", async () => {
  await answering(({ counts, usage }) => ({
    counts: (length: 14 | 30) => { const all = counts(length); return { ...all, days: all.days.slice(-1), middle_seconds_before: null }; },
    usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return of[1] === "day" ? { ...page, items: page.items.slice(-1) } : page; },
  }));
  await open("overview", { until: ".cp-figures .cp-change" });
  await sees(() => expect(figureOf("Cost at list price").querySelector(".cp-change")).not.toBeNull());
  expect(["Messages answered", "Cost at list price"].map((name) => [figureOf(name).querySelector(".cp-figure")!.textContent, figureOf(name).querySelector(".cp-change")!.textContent])).toEqual(Array(2).fill(["Not known", "No full day yetNothing to compare with yet"]));
});

test("the number of what failed is of these days, and the way to the list promises no number", async () => {
  await open("overview", { until: ".cp-chart" });
  await sees(() => expect(card("What she did").querySelector(".cp-go")).not.toBeNull());
  expect([card("What she did").querySelector(".cp-go")!.textContent, card("What she did").textContent]).toEqual(["See what failed", expect.stringMatching(/\d+ failed\. See what failed/)]);
});

test("the last changes are read, heard and walked through where they are seen", async () => {
  const titles = () => [...main().querySelectorAll(".cp-dash > *")].map((c) => c.querySelector("h2")?.textContent ?? c.className);
  await open("overview", { until: ".cp-lately li" });
  expect(titles().at(-1)).toBe("Last changes");
  await gone();
  // Not as a spy, for each opening of a page puts those back.
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 1500 });
  onTestFinished(() => void delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth);
  await open("overview", { until: ".cp-lately li" });
  expect(titles().slice(0, 3)).toEqual(["Connections", "Health", "Last changes"]);
});

test("of a Nora who is new no group is drawn, for there is none", async () => {
  (await import("../api/sample/begin")).beginSession({ secret: "x", ceremony: "c", credential: {} } as never);
  await open("overview");
  expect([card("Groups").querySelector("[role=img], svg.recharts-surface, table"), card("Groups").textContent!.includes("Friends")]).toEqual([null, false]);
});

test("a change that failed or is not over is not told as done among the last ones", async () => {
  const one = (id: string, more: object) => ({ id, change: "credential_replaced", subject: "telegram", name: "Telegram", before: null, after: null, at: "2026-12-28T07:00:00Z", by: { id: "person-theo", name: "Theo" }, outcome: "done", reason: null, ...more });
  const items = [one("1", { outcome: "failed", reason: "turned_away" }), one("2", { outcome: "running" }), one("3", {}), one("4", { change: "disconnected", outcome: "failed", reason: "no_answer" }), one("5", { change: "comet" })];
  await open("overview", { real: (url) => (url.pathname.endsWith("/configuration-changes") ? new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items, order: "at desc", complete: true, next_cursor: null } })) : null) });
  expect([...main().querySelectorAll(".cp-lately li")].map((li) => [li.querySelector("a")!.textContent, li.querySelector(".st")?.textContent])).toEqual([
    ["Couldn't replace the key for Telegram.", "Failed"], ["Started to replace the key for Telegram.", "Under way"], ["Replaced the key for Telegram.", undefined], ["Couldn't disconnect Telegram.", "Failed"],
    // What it was has no name in this version, so that it went well isn't said either.
    ["Changed something that this version has no name for.", "Not known"],
  ]);
});
