import { beforeEach, expect, test, vi } from "vitest";
import type { Setting } from "../api/panel";
import { at, box, button, choose, main, open, press, proven, sees, type } from "./inTest";

const row = (name: string) => [...main().querySelectorAll<HTMLElement>(".cp-sets > li")].find((li) => li.querySelector("b")!.textContent === name)!;
const asks = (name: string) => row(name).querySelector(".cp-ask > p[role=status]")?.textContent ?? null;
const alert = (name: string) => row(name).querySelector(".cp-ask [role=alert]")?.textContent;
const holds = (name: string) => row(name).querySelector(".cp-holds")!.textContent;
const field = (name: string) => row(name).querySelector("input")!;
const save = (name: string) => press(row(name).querySelector("button[type=submit]"));
const demo = async () => (await import("../api/demo")).demo;
/** The sample with one more setting, or with another in place of its own. */
async function declares(...some: (Partial<Setting> & Pick<Setting, "id">)[]) {
  const sample = await import("../api/sample/panel"), { settings } = sample, plain: Setting = { ...settings().items[0]!, kind: "text", choices: null, open: false, value: "a", standard: true, default: "a", applies: "at_once", runs: null, more: null, at_host: false, changed: null };
  const named = (name: string) => { const words = { name, about: `About ${name}` }; return { en: words, "zh-Hant-HK": words, "zh-Hans": words }; };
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
  expect(holds("Effort when talking")).toMatch(/^Low.?Set .* by InesBack to the default/);
  await choose("Effort when talking", "High");
  expect(asks("Effort when talking")).toBe("From Low to High. This costs more. It counts at once.");
  const { settings } = await import("../api/sample/panel"), now = () => settings().items.find((s) => s.id === "talking.effort")!.value;
  expect(now()).toBe("low");
  await save("Effort when talking");
  await sees(() => expect(holds("Effort when talking")).toMatch(/^High.?Set .* by Ines.*Saved$/));
  expect([now(), asks("Effort when talking")]).toEqual(["high", null]);
});

test("without proof from a moment ago nothing is changed, and what was chosen stays chosen", async () => {
  await open("behaviour");
  (await import("../api/sample/state")).sampleState.signedInAgain = false;
  await choose("Effort when talking", "Medium");
  await save("Effort when talking");
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button(box.querySelector("[role=dialog]")!, "Leave it as it is"));
  const { settings } = await import("../api/sample/panel");
  expect([settings().items.find((s) => s.id === "talking.effort")!.value, asks("Effort when talking")]).toEqual(["low", expect.stringContaining("From Low to Medium")]);
});

test("more is said only of what costs, reaches or keeps more, and of a name nobody can weigh that it may", async () => {
  const { isMore } = await import("./Setting"), of = (more: Setting["more"], value: Setting["value"], choices: string[] | null = null) => ({ more, value, choices });
  expect([isMore(of("costs", 3), 4), isMore(of("costs", 3), 2), isMore(of("keeps", false), true), isMore(of("keeps", true), false)]).toEqual(["will", null, "will", null]);
  expect([isMore(of("costs", "a", ["a", "b"]), "b"), isMore(of("costs", "b", ["a", "b"]), "a"), isMore(of("costs", "a", ["a", "b"]), "x"), isMore(of(null, 3), 4)]).toEqual(["will", null, "may", null]);
});

test("a number that its bounds do not take is not sent, and it says between which it has to lie", async () => {
  await open("behaviour");
  await type(field("At most in a day"), "400");
  expect([alert("At most in a day"), row("At most in a day").querySelector("button[type=submit]")!.hasAttribute("disabled"), field("At most in a day").getAttribute("aria-invalid")]).toEqual(["From 1 to 20", true, "true"]);
  await type(field("At most in a day"), "2.5");
  expect(alert("At most in a day")).toBe("A whole number From 1 to 20.");
  await type(field("At most in a day"), "");
  expect(alert("At most in a day")).toBe("This has to be a number. From 1 to 20.");
});

test("somebody else who was first is never overwritten unseen: it is said what they set, and then asked again", async () => {
  await open("behaviour");
  await proven();
  await type(field("At most in a day"), "5");
  (await demo()).meanwhile.set(true);
  await save("At most in a day");
  await sees(() => expect(asks("At most in a day")).toMatch(/^Somebody else has set it to 4 times meanwhile\. From 4 times to 5 times\./));
  const { settings } = await import("../api/sample/panel"), now = () => settings().items.find((s) => s.id === "unasked.most")!.value;
  expect([now(), row("At most in a day").querySelector("button[type=submit]")!.textContent]).toEqual([4, "Save mine all the same"]);
  await save("At most in a day");
  await sees(() => expect(now()).toBe(5));
});

test("what Nora refuses says why, and leads to what is missing", async () => {
  await open("behaviour");
  await proven();
  await choose("Provider", "Second Models");
  await save("Provider");
  await sees(() => expect(alert("Provider")).toMatch(/^She has no key for Second Models yet, and couldn't start with it\./));
  expect(row("Provider").querySelector(".cp-ask a")!.getAttribute("href")).toBe("/panel/connections/models-2");
  await type(field("Quiet hours"), "at night");
  await save("Quiet hours");
  await sees(() => expect(alert("Quiet hours")).toBe("Nora doesn't take this value."));
});

test("what counts from the next start is stored at once and shown beside what runs", async () => {
  await open("behaviour");
  await proven();
  expect(main().querySelector(".note")!.textContent).toMatch(/^1 change waits for the next start\./);
  await type(field("Conversations at once"), "6");
  expect(asks("Conversations at once")).toContain("It counts from the next start of Nora. Until then she runs as she does now.");
  await save("Conversations at once");
  await sees(() => expect(row("Conversations at once").querySelector(".cp-later")!.textContent).toBe("Runs now: 2. From the next start: 6."));
});

test("a setting goes back to its default, and one without a default has no way there", async () => {
  await open("behaviour");
  await proven();
  await press(row("Make pictures").querySelector("[data-slot=button]"));
  expect(asks("Make pictures")).toBe("From Off back to the default, On. This costs more. It counts at once.");
  await save("Make pictures");
  await sees(() => expect(holds("Make pictures")).toBe("DefaultSaved"));
  expect(holds("Talking")).not.toContain("Back to the default");
  // One that this release does not take holds nothing, and can be cleared away.
  expect(row("Where people were").querySelector(".cp-later")!.textContent).toBe("“400 days” is stored. This version of Nora doesn't take it, so the default holds.");
  expect(holds("Where people were")).toContain("Back to the default");
});

test("a setting is found by typing, and what was typed stands in the address", async () => {
  await open("behaviour");
  await type(main().querySelector("[type=search]"), "unasked");
  await sees(() => expect([...main().querySelectorAll(".cp-sets > li b:first-child")].map((b) => b.textContent)).toEqual(["Speaks without being asked", "At most in a day", "Quiet hours"]));
  expect(at.search).toEqual({ find: "unasked" });
  await type(main().querySelector("[type=search]"), "zebra");
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("No setting is called that, or does that.Show all of them"));
  await press(button(main(), "Show all of them"));
  await sees(() => expect(main().querySelectorAll(".cp-sets > li")).toHaveLength(15));
  expect(at.search).toEqual({});
});

test("the address of one setting leads to it", async () => {
  await open("behaviour", { item: "unasked.most" });
  expect([...main().querySelectorAll("[data-sought]")].map((li) => li.querySelector("b")!.textContent)).toEqual(["At most in a day"]);
});
