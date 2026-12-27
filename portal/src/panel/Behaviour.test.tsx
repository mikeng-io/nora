import { act } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Setting } from "../api/panel";
import { at, box, button, choose, gone, main, open, press, proven, sees, type } from "./inTest";

const row = (name: string) => [...main().querySelectorAll<HTMLElement>(".cp-sets > li")].find((li) => li.querySelector("b")!.textContent === name)!;
const asks = (name: string) => row(name).querySelector(".cp-ask > p[role=status]")?.textContent ?? null;
const alert = (name: string) => row(name).querySelector(".cp-ask [role=alert]")?.textContent;
const holds = (name: string) => row(name).querySelector(".cp-holds")!.textContent;
const field = (name: string) => row(name).querySelector("input")!;
const save = (name: string) => press(row(name).querySelector("button[type=submit]"));
const demo = async () => (await import("../api/demo")).demo;
/** The sample with one more setting, or with another in place of its own. */
async function declares(...some: (Partial<Setting> & Pick<Setting, "id">)[]) {
  const sample = await import("../api/sample/panel"), { settings } = sample, plain: Setting = { ...settings().items[0]!, kind: "text", choices: null, value: "a", standard: true, default: "a", applies: "at_once", runs: null, runs_known: true, readers: [], more: null, at_host: false, changed_at: null, changed_by: null };
  const named = (name: string) => { const words = { name, about: `About ${name}`, choices: {}, unit: null }; return { en: words, "zh-Hant-HK": words, "zh-Hans": words }; };
  vi.doMock("../api/sample/panel", () => ({ ...sample, settings: () => ({ ...settings(), items: some.map((s) => ({ ...plain, words: named(s.id), ...s })) }) }));
}
beforeEach(() => void vi.doUnmock("../api/sample/panel"));

test("a setting that the page has never heard of is drawn by its declaration alone", async () => {
  await declares({ id: "one", kind: "flag", value: true, default: true }, { id: "two", kind: "number", value: 5, default: 5, least: 1, most: 9, whole: true }, { id: "three", choices: ["a", "b"] }, { id: "four", choices: Array.from({ length: 30 }, (_, i) => `n${i}`), value: "n1" }, { id: "five" }, { id: "six", at_host: true, value: "kept" });
  await open("behaviour");
  expect(["one", "two", "three", "four", "five"].map((id) => row(id).querySelector("[role=switch], [role=combobox], input:not([aria-hidden])")!).map((e) => [e.tagName, e.getAttribute("role"), document.getElementById(e.getAttribute("aria-labelledby")!)!.textContent])).toEqual([
    ["BUTTON", "switch", "one"], ["INPUT", null, "two"], ["BUTTON", "combobox", "three"], ["INPUT", "combobox", "four"], ["INPUT", null, "five"],
  ]);
  expect([holds("six"), row("six").querySelector("button, input")]).toEqual(["keptHeld by the file on Nora's own machine", null]);
});

test("what follows is said before anything counts, and it counts once it is saved", async () => {
  await open("behaviour");
  await proven();
  expect(holds("Effort")).toMatch(/^Medium.?Set .* by InesBack to the default/);
  await choose("Effort", "High");
  expect(asks("Effort")).toBe("From Medium to High. This costs more. It counts from the next start of Nora. Until then she runs as she does now.");
  const { settings } = await import("../api/sample/panel"), now = () => settings().items.find((s) => s.id === "llm.reasoning_effort")!.value;
  expect(now()).toBe("medium");
  await save("Effort");
  await sees(() => expect(holds("Effort")).toMatch(/^High.?Set .* by Ines.*Saved$/));
  expect([now(), asks("Effort")]).toEqual(["high", null]);
});

test("without proof from a moment ago nothing is changed, and what was chosen stays chosen", async () => {
  await open("behaviour");
  (await import("../api/sample/state")).sampleState.signedInAgain = false;
  await choose("Effort", "Maximum");
  await save("Effort");
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button(box.querySelector("[role=dialog]")!, "Leave it as it is"));
  const { settings } = await import("../api/sample/panel");
  expect([settings().items.find((s) => s.id === "llm.reasoning_effort")!.value, asks("Effort")]).toEqual(["medium", expect.stringContaining("From Medium to Maximum")]);
});

test("more is said only of what costs, reaches or keeps more, and of a name nobody can weigh that it may", async () => {
  const { isMore } = await import("./Setting"), of = (more: Setting["more"], value: Setting["value"], choices: string[] | null = null) => ({ more, value, choices });
  expect([isMore(of("costs", 3), 4), isMore(of("costs", 3), 2), isMore(of("keeps", false), true), isMore(of("keeps", true), false)]).toEqual(["will", null, "will", null]);
  expect([isMore(of("costs", "a", ["a", "b"]), "b"), isMore(of("costs", "b", ["a", "b"]), "a"), isMore(of("costs", "a", ["a", "b"]), "x"), isMore(of(null, 3), 4)]).toEqual(["will", null, "may", null]);
});

test("a number that its bounds do not take is not sent, and it says between which it has to lie", async () => {
  const asked: string[] = [];
  await open("behaviour", { real: (url) => { asked.push(url.pathname); return null; } });
  // All of a number is seen in its field, however long it is.
  expect(field("Quiet before she reflects").size).toBeGreaterThan(field("Quiet before she reflects").value.length);
  await type(field("Quiet before she reflects"), "-4");
  expect([alert("Quiet before she reflects"), row("Quiet before she reflects").querySelector("button[type=submit]")!.hasAttribute("disabled"), field("Quiet before she reflects").getAttribute("aria-invalid")]).toEqual(["At least 0", true, "true"]);
  // Nor by the Return key, which asks no button.
  await proven();
  await act(async () => { field("Quiet before she reflects").form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); });
  await act(async () => { await new Promise((go) => setTimeout(go, 500)); });
  expect([asked.filter((path) => path.endsWith("/operations")), alert("Quiet before she reflects")]).toEqual([[], "At least 0"]);
  await type(field("Quiet before she reflects"), "");
  expect(alert("Quiet before she reflects")).toBe("This has to be a number. At least 0.");
});

test("somebody else who was first is never overwritten unseen: it is said what they set, and then asked again", async () => {
  await open("behaviour");
  await proven();
  await type(field("Quiet before she reflects"), "600");
  (await demo()).next.set("first");
  await save("Quiet before she reflects");
  await sees(() => expect(asks("Quiet before she reflects")).toMatch(/^Somebody else has set it to 1,260 seconds meanwhile\. From 1,260 seconds to 600 seconds\./));
  // It is said beside the question, and not a second time as a refusal.
  expect(row("Quiet before she reflects").querySelector(".cp-ask .danger")).toBeNull();
  const { settings } = await import("../api/sample/panel"), now = () => settings().items.find((s) => s.id === "cognition.quiet_seconds")!.value;
  expect([now(), row("Quiet before she reflects").querySelector("button[type=submit]")!.textContent]).toEqual([1260, "Save mine all the same"]);
  await save("Quiet before she reflects");
  await sees(() => expect(now()).toBe(600));
});

/** What Nora answers to the next change, in place of what the sample would. */
async function refuses(answer: object) {
  const sample = await import("../api/sample/settings");
  vi.doMock("../api/sample/settings", () => ({ ...sample, changeSetting: () => answer }));
}
afterEach(() => void vi.doUnmock("../api/sample/settings"));

test("what Nora refuses says why, and leads to what is missing", async () => {
  await open("behaviour");
  await proven();
  await type(field("Main model"), "talker-small");
  await save("Main model");
  await sees(() => expect(holds("Main model")).toContain("Saved"));
  await choose("Effort", "Maximum");
  await save("Effort");
  await sees(() => expect(alert("Effort")).toBe("Nora couldn't start with this. The model does not think this much or this little."));
});

test("a provider without a key is told as one before it is chosen, with the way to give it one, and Nora takes it all the same", async () => {
  await open("behaviour");
  await proven();
  await choose("Model provider", "anthropic no key yet");
  const asks = () => row("Model provider").querySelector(".cp-ask");
  expect([asks()!.textContent, asks()!.querySelector("a")!.getAttribute("href")]).toEqual([expect.stringContaining("She has no key for anthropic yet. Once this counts she gets no answer there."), "/panel/connections/models.anthropic"]);
  await save("Model provider");
  await sees(() => expect(holds("Model provider")).toContain("Saved"));
  await gone();
  // What that made of it is told wherever it needs somebody.
  await open("connections");
  expect([...main().querySelectorAll(".cp-way")].filter((w) => w.querySelector(".cp-do")).map((w) => [w.querySelector("a")!.textContent, w.querySelector(".st")!.textContent])).toEqual([["WhatsApp", "Needs you"], ["anthropic", "No key"]]);
  await gone();
  await open("overview", { until: ".cp-needs" });
  expect([...main().querySelectorAll(".cp-needs b")].map((b) => b.textContent)).toContain("anthropic has no key.");
});

test("whoever may not see her keys is told that this is not theirs to know, and not that there is one", async () => {
  const sample = await import("../api/sample/manage");
  vi.doMock("../api/sample/manage", () => ({ ...sample, setupList: () => ({ ...sample.setupList(), payload: { items: [], order: "", complete: true } }) }));
  await open("behaviour", { places: (all) => all.filter((x) => x.kind === "instance").map((x) => ({ ...x, actions: ["manage_settings"] as never })) });
  vi.doUnmock("../api/sample/manage");
  await choose("Model provider", "anthropic");
  const asks = row("Model provider").querySelector(".cp-ask")!;
  expect([asks.textContent, asks.querySelector("a")]).toEqual([expect.stringContaining("Whether she has a key for anthropic is told only to whoever manages her accounts and keys."), null]);
});

test("where Nora can't hold a key she refuses a provider that has none, and that leads to it", async () => {
  await refuses({ reason: "no_credential", names: ["search.provider"] });
  await open("behaviour");
  await proven();
  await choose("Search service", "Exa no key yet");
  await save("Search service");
  await sees(() => expect(alert("Search service")).toMatch(/^She has no key for Exa yet, and couldn't start with it\./));
  expect(row("Search service").querySelector(".cp-ask a")!.getAttribute("href")).toBe("/panel/connections/exa");
});

test("a rule that nobody has words for is told as what it means, and of a file that says otherwise which setting it is about", async () => {
  await refuses({ reason: "clash", names: ["llm.model"], rule: null });
  await open("behaviour");
  await proven();
  await type(field("Main model"), "talker-small");
  await save("Main model");
  await sees(() => expect(alert("Main model")).toBe("Nora couldn't start with this. "));
  await refuses({ reason: "in_file", names: ["speech.tts.voice"] });
  vi.resetModules();
  await gone();
  await open("behaviour");
  await proven();
  await type(field("Voice"), "alto");
  await save("Voice");
  await sees(() => expect(alert("Voice")).toBe("The file on Nora's own machine still gives Voice another value. It has to be taken out there first."));
});

test("a change that Nora has only noted is on its way, and is not said to be done before she did it", async () => {
  await open("behaviour");
  await proven();
  (await demo()).next.set("slow");
  await press(row("Speak without being asked").querySelector("[role=switch]"));
  await save("Speak without being asked");
  // Not by `sees`: within it React holds back what is drawn until it has ended.
  await vi.waitFor(() => expect(row("Speak without being asked").querySelector(".cp-noted")?.textContent).toBe("On its way. Nora has noted it and not done it yet."), { timeout: 4_000, interval: 10 });
  const { settings } = await import("../api/sample/panel"), now = () => settings().items.find((s) => s.id === "heartbeat.enabled")!.value;
  // It can't be taken back, and nothing says that it is saved.
  expect([now(), row("Speak without being asked").querySelectorAll(".cp-ask button").length, holds("Speak without being asked")]).toEqual([true, 0, expect.not.stringContaining("Saved")]);
  await sees(() => expect(holds("Speak without being asked")).toContain("Saved"));
  expect([now(), row("Speak without being asked").querySelector(".cp-noted")]).toEqual([false, null]);
});

test("one that Nora never took is said not to be done, and what was chosen stays chosen", async () => {
  await open("behaviour");
  await proven();
  (await demo()).next.set("never");
  await press(row("Speak without being asked").querySelector("[role=switch]"));
  await save("Speak without being asked");
  await sees(() => expect(alert("Speak without being asked")).toBe("Nora didn't take it in time, so nothing was changed. Try again."));
  expect(row("Speak without being asked").querySelector("[role=switch]")!.getAttribute("aria-checked")).toBe("false");
  await save("Speak without being asked");
  await sees(() => expect(holds("Speak without being asked")).toContain("Saved"));
});

test("what counts from the next start is stored at once and shown beside what runs", async () => {
  await open("behaviour");
  await proven();
  expect(main().querySelector(".note")!.textContent).toMatch(/^2 changes wait for the next start\./);
  await type(field("Quiet before she reflects"), "900");
  expect(asks("Quiet before she reflects")).toContain("It counts from the next start of Nora. Until then she runs as she does now.");
  await save("Quiet before she reflects");
  await sees(() => expect(row("Quiet before she reflects").querySelector(".cp-later")!.textContent).toBe("Runs now: 1,800 seconds. From the next start: 900 seconds."));
});

test("where it is not recorded what runs, the page says so and shows nothing as running", async () => {
  await declares({ id: "one", applies: "next_start", runs_known: false, standard: false });
  await open("behaviour");
  expect([main().querySelector(".note")!.textContent, main().querySelector(".cp-later")]).toEqual(["What runs now isn't known until Nora has started again. What is shown is what is set.", null]);
});

test("a setting goes back to its default, and one without a default has no way there", async () => {
  await open("behaviour");
  await proven();
  await press(row("Listen to voice notes").querySelector("[data-slot=button]"));
  expect(asks("Listen to voice notes")).toMatch(/^From On back to the default, Off\./);
  await save("Listen to voice notes");
  await sees(() => expect(holds("Listen to voice notes")).toBe("DefaultSaved"));
  expect(holds("Main model")).not.toContain("Back to the default");
});

test("a stored value that this version does not take is told with what holds instead, and can be replaced", async () => {
  await open("behaviour");
  await proven();
  expect([row("Search service").querySelector(".cp-later")!.textContent, holds("Search service")]).toEqual(["“brave” is stored. This version of Nora doesn't take it, so Tavily holds.", expect.stringContaining("Back to the default")]);
  // It is what stands there, so it is what a change says that it saw.
  await choose("Search service", "Exa no key yet");
  await save("Search service");
  await sees(() => expect([row("Search service").querySelector(".cp-later")?.textContent, holds("Search service")]).toEqual(["Runs now: Tavily. From the next start: Exa.", expect.stringMatching(/^Exa/)]));
});

test("a setting is found by typing, and what was typed stands in the address", async () => {
  await open("behaviour");
  await type(main().querySelector("[type=search]"), "speech");
  await sees(() => expect([...main().querySelectorAll(".cp-sets > li b:first-child")].map((b) => b.textContent)).toEqual(["Listen to voice notes", "Speak in voice channels", "Voice"]));
  expect(at.search).toEqual({ find: "speech" });
  await type(main().querySelector("[type=search]"), "zebra");
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("No setting is called that, or does that.Show all of them"));
  await press(button(main(), "Show all of them"));
  await sees(() => expect(main().querySelectorAll(".cp-sets > li")).toHaveLength(15));
  expect(at.search).toEqual({});
});

test("the address of one setting leads to it", async () => {
  const came: Element[] = [];
  Object.assign(HTMLElement.prototype, { scrollIntoView(this: Element) { came.push(this); } });
  await open("behaviour", { item: "cognition.quiet_seconds" });
  Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
  expect(came).toContain(row("Quiet before she reflects"));
  expect([...main().querySelectorAll("[data-sought]")].map((li) => li.querySelector("b")!.textContent)).toEqual(["Quiet before she reflects"]);
});

test("what other services read too counts once all of them were started again, and nothing is said of what runs", async () => {
  await open("behaviour");
  await press(row("Follow where members are").querySelector("[role=switch]"));
  expect(asks("Follow where members are")).toBe("From On to Off. It counts once all of Nora's services are started again. Until then she runs as she does now.");
  expect([...main().querySelectorAll(".note")].map((n) => n.textContent).filter((t) => t!.startsWith("What runs now"))).toEqual([]);
});
