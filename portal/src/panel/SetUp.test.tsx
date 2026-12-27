import { expect, test, vi } from "vitest";
import type { Step } from "../api/panel";
import type { Place } from "../api/managed";
import { answering, button, choose, gone, main, menu, open, press, proven, sees, type } from "./inTest";

const sample = async () => ({ ...(await import("../api/sample/begin")), state: (await import("../api/sample/state")).sampleState });
/** A Nora who is new, as the page behind the set-up link leaves her. */
async function anew() { await proven(); (await sample()).beginSession({ secret: "x", ceremony: "c", credential: {} } as never); }
const NAMES = ["Your passkey", "A model", "A group", "A chat account for Nora", "Your own chat account", "A room", "Her first answer"];
const states = () => Object.fromEntries([...main().querySelectorAll(".cp-steps > li")].map((li) => [li.querySelector(".cp-step b, .cp-over")!.textContent, li.querySelector(".cp-step .st")!.textContent]));
const now = () => main().querySelector("[aria-current=step]"), doing = () => main().querySelector(".cp-doing")!, on = () => now()?.querySelector(".cp-over")?.textContent;
const left = () => main().querySelector(".cp-left")!.textContent;
/** The steps as they are but for these. */
const having = (more: Partial<Record<Step["id"], Step["state"]>>) => answering(({ steps }) => ({ steps: () => ({ complete: true, items: steps().items.map((s) => ({ ...s, state: more[s.id] ?? "done" })) }) }));

test("a new Nora's steps stand in their order, the first that is left is open, and whoever comes back goes on there", async () => {
  await anew();
  await open("set-up");
  expect([Object.keys(states()), on(), left()]).toEqual([NAMES, "A model", "6 steps are left."]);
  expect(main().querySelectorAll(".cp-doing")).toHaveLength(1);
  // Each has an address of its own, whether it is the next one or not.
  expect([...main().querySelectorAll(".cp-over")].map((a) => a.getAttribute("href"))).toEqual(["model", "group", "account", "own_account", "room", "answer"].map((s) => `/panel/set-up/${s}`));
});

test("a step can be opened out of its turn at its own address, and one that is done opens none", async () => {
  await anew();
  await open("set-up", { item: "room" });
  expect([on(), doing().textContent]).toEqual(["A room", expect.stringContaining("A room belongs to a group, and there is none yet.")]);
  await having({ group: "open" });
  await open("set-up", { item: "model" });
  expect(on()).toBe("A group");
});

test("from nothing to her first answer: each is done right here, that is said, and the next one has the keyboard", async () => {
  await anew();
  await open("set-up");
  const passed = async (was: string, next: string, count: string) => {
    await sees(() => expect([on(), left()]).toEqual([next, `Done: ${was}. ${count}`]));
    expect(document.activeElement).toBe(now()!.querySelector(".cp-over"));
  };
  // Without a key there is nothing to choose a model from.
  expect(main().querySelector("[data-setting]")).toBeNull();
  await type(doing().querySelector("form input"), "sk-sample-0000");
  await press(button(doing(), "Try it"));
  await sees(() => expect(main().querySelectorAll("[data-setting]")).toHaveLength(2));
  expect(main().querySelector("[data-setting='llm.provider'] [role=combobox]")!.textContent).toContain("Choose one");
  await choose("Model provider", "openrouter");
  await press(button(main().querySelector("[data-setting='llm.provider']")!, "Save"));
  await sees(() => expect(main().querySelector("[data-setting='llm.provider'] .cp-ask")).toBeNull());
  await type(main().querySelector("[data-setting='llm.model'] input"), "talker-large");
  await press(button(main().querySelector("[data-setting='llm.model']")!, "Save"));
  await passed("A model", "A group", "5 steps are left.");
  await type(doing().querySelector("input"), "Friends");
  await press(button(doing(), "Add a group"));
  await passed("A group", "A chat account for Nora", "4 steps are left.");
  await type(doing().querySelector("form input"), "12345:sample");
  await press(button(doing(), "Try it"));
  await sees(() => expect(doing().textContent).toContain("Whose account is it?"));
  await press(doing().querySelector(".cp-give button"));
  await passed("A chat account for Nora", "Your own chat account", "3 steps are left.");
  await press(button(doing(), "I'm about to write to her"));
  await sees(() => expect(doing().querySelector(".cp-how-to input")).not.toBeNull());
  await type(doing().querySelector(".cp-how-to input"), "7k2m-9qxd");
  await press(button(doing(), "Go on"));
  await sees(() => expect(button(doing(), "It's mine")).toBeDefined());
  await press(button(doing(), "It's mine"));
  await passed("Your own chat account", "A room", "2 steps are left.");
  // It is said in the room itself, so nobody has to look for its id.
  expect(doing().querySelector(".cp-say")!.textContent).toContain("register this room to the Friends unit");
}, 30_000);

test("a step that is put aside is asked for no more and says so, and is found again where the rest of this Nora is", async () => {
  await anew();
  await open("set-up", { item: "own_account" });
  await press(button(doing(), "Put it aside"));
  await sees(() => expect([states()["Your own chat account"], left()]).toEqual(["Put aside", "Put aside: Your own chat account. 5 steps are left."]));
  // The next one is open now, though the address is still that of the one before, which opens when it is asked for.
  expect([on(), document.activeElement?.textContent]).toEqual(["A model", "A model"]);
  await press([...main().querySelectorAll(".cp-over")].find((a) => a.textContent === "Your own chat account"));
  expect([on(), left(), button(doing(), "Take it up again")?.disabled]).toEqual(["Your own chat account", "5 steps are left.", false]);
  await gone();
  await open("instance");
  const again = [...main().querySelectorAll("a")].find((a) => a.getAttribute("href") === "/panel/set-up/own_account");
  expect(again?.textContent).toBe("Take it up again Your own chat account");
  // What runs here is told to whoever looks after the main group, and there is none yet.
  expect([main().textContent!.includes("What runs here is told to whoever looks after her main group."), main().querySelector("a[href='/panel/rooms/new-group']") !== null]).toEqual([true, true]);
  await gone();
  await open("set-up", { item: "own_account" });
  expect(doing().querySelector("input")).toBeNull();
  await press(button(doing(), "Take it up again"));
  await sees(() => expect(states()["Your own chat account"]).toBe("Still to do"));
  expect(on()).toBe("Your own chat account");
});

test("a step that is done elsewhere, in a chat or by somebody else, is seen without asking again", async () => {
  await anew();
  await open("set-up", { item: "own_account" });
  (await sample()).state.claimed = true;
  await sees(() => expect([states()["Your own chat account"], left()]).toEqual(["Done", "Done: Your own chat account. 5 steps are left."]));
});

test("where only what was put aside is left, not everything is set up", async () => {
  await having({ room: "aside" });
  await open("set-up");
  expect([left(), now(), button(main(), "Put it aside")]).toEqual(["Nothing is left but what was put aside.", null, undefined]);
  expect(menu()).not.toContain("Set up");
  await gone();
  await having({});
  await open("set-up");
  expect(left()).toBe("Everything is set up.");
});

/** Whoever holds these alone on the whole of it. */
const only = (...actions: string[]) => (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: actions as never } : x));
test.each<[Step["id"], string[]]>([["model", ["manage_settings"]], ["account", ["manage_settings"]], ["model", ["manage_credentials"]]])("the step of %s asks for nothing of whoever holds %s alone, and says whose it is", async (item, actions) => {
  await having({ [item]: "open" });
  await open("set-up", { item, places: only(...actions) });
  expect([doing().textContent, doing().querySelectorAll("button, input").length]).toEqual(["This takes a right that you don't have. Somebody else who looks after Nora does it.", 0]);
});

test("one's own account has to wait until she has one to be written to", async () => {
  await having({ account: "open", own_account: "open" });
  await open("set-up", { item: "own_account" });
  expect([button(doing(), "I'm about to write to her"), [...doing().querySelectorAll("a")].map((a) => a.getAttribute("href"))]).toEqual([undefined, ["/panel/set-up/account"]]);
});

test("a model that was chosen since she started is no use before the next start, and the last step says so", async () => {
  const later = "She takes up her model at her next start";
  await having({ answer: "open" });
  await open("set-up");
  expect(doing().textContent).not.toContain(later);
  await gone();
  await answering(({ steps, settings }) => ({
    steps: () => ({ complete: true, items: steps().items.map((s) => ({ ...s, state: s.id === "answer" ? "open" : "done" })) }),
    settings: () => { const all = settings(); return { ...all, items: all.items.map((s) => (s.id === "llm.model" ? { ...s, applies: "next_start", changed_at: new Date(Date.now()).toISOString() } : s)) }; },
  }));
  await open("set-up");
  await sees(() => expect(doing().textContent).toContain(later));
});

test("what the settings say of the next start is asked for only by whoever may see them", async () => {
  await having({ answer: "open" });
  const { client } = await open("set-up", { places: only("manage_credentials") });
  expect([doing().textContent, client.getQueryState(["managed", "panel", "settings"])?.dataUpdatedAt ?? 0]).toEqual([expect.stringContaining("Write to Nora"), 0]);
});

/* one's own account */

const CODE = ".cp-how-to input";
async function writes() {
  await having({ own_account: "open" });
  await proven();
  await open("set-up");
  await press(button(doing(), "I'm about to write to her"));
  await sees(() => expect(doing().querySelector(CODE)).not.toBeNull());
}
async function brings(code: string) { await type(doing().querySelector(CODE), code); await press(button(doing(), "Go on")); }
const why = () => doing().querySelector(".note.bad, .note[role=alert], [role=alert]")?.textContent;

test("she says where she can be written to and until when, and nothing goes out before a code is typed", async () => {
  await writes();
  expect([...doing().querySelectorAll(".cp-reach li")].map((li) => [li.querySelector("b")!.textContent, li.querySelector("a")?.getAttribute("href")])).toContainEqual(["@nora_sample_bot", "https://t.me/nora_sample_bot"]);
  expect([doing().querySelector(".cp-say")!.textContent!.replace("Copy", ""), button(doing(), "Go on")!.disabled]).toEqual(["!!!link", true]);
});

test.each([["nonsense", "She knows no such code."], ["taken", "Nora knows this account as somebody's already."], ["shut", "This account was shut out of something here"]])("the code %s is refused with its reason, and another can be typed", async (code, reason) => {
  await writes();
  await brings(code);
  await sees(() => expect(why()).toContain(reason));
  expect(doing().querySelector<HTMLInputElement>(CODE)!.value).toBe(code);
  await type(doing().querySelector(CODE), "7k2m-9qxd");
  expect(why()).toBeUndefined();
});

test("three wrong codes end it, and a new wait leads on", async () => {
  await writes();
  for (const code of ["a", "b"]) { await brings(code); await sees(() => expect(why()).toContain("She knows no such code.")); }
  await brings("c");
  await sees(() => expect(why()).toContain("too many codes were wrong"));
  expect([doing().querySelector(CODE), button(doing(), "I'm about to write to her")?.disabled]).toEqual([null, false]);
});

test("whose account the code came from is said, and it is nobody's before they say that it is theirs", async () => {
  await writes();
  await brings("7k2m-9qxd");
  await sees(() => expect(doing().querySelector(".cp-ask")?.textContent).toContain("Telegram, Ines, ends in 4127"));
  const { state } = await sample();
  expect(state.claimed).toBe(false);
  await press(button(doing(), "It isn't mine"));
  expect([doing().querySelector(".cp-ask"), doing().querySelector<HTMLInputElement>(CODE)!.value, state.claimed]).toEqual([null, "", false]);
});

test("once the time is over the code is asked for no more", async () => {
  const early = setTimeout;
  vi.stubGlobal("setTimeout", (does: () => void, ms = 0) => early(does, ms > 60_000 ? 1_500 : ms));
  await writes();
  await sees(() => expect(doing().textContent).toContain("The time for it is over."));
  expect([doing().querySelector(CODE), button(doing(), "I'm about to write to her")?.disabled]).toEqual([null, false]);
});

test("an address that she gives for herself and that no browser opens safely is there to read", async () => {
  const sample = await import("../api/sample/begin");
  vi.doMock("../api/sample/begin", () => ({ ...sample, awaitAccount: () => ({ until: new Date(Date.now() + 600_000).toISOString(), reach: [{ platform: "telegram", account: "@nora", url: "javascript:alert(1)" }] }) }));
  vi.resetModules();
  await writes();
  vi.doUnmock("../api/sample/begin");
  const row = doing().querySelector(".cp-reach li")!;
  expect([row.querySelector("a"), row.textContent]).toEqual([null, expect.stringContaining("so it leads nowhere: javascript:alert(1)")]);
});

test("where she takes no words said in a room the step leads to adding it by its id", async () => {
  const sample = await import("../api/sample/registry");
  vi.doMock("../api/sample/registry", () => ({ ...sample, registered: (all: Place[]) => sample.registered(all).map(({ words_inside: _, ...x }) => x) }));
  vi.resetModules();
  await having({ room: "open" });
  await open("set-up");
  vi.doUnmock("../api/sample/registry");
  expect([doing().querySelector(".cp-say"), doing().textContent, doing().querySelector("a")!.getAttribute("href")]).toEqual([null, expect.stringContaining("Then tell Nora which room it is."), "/panel/rooms/new"]);
});
