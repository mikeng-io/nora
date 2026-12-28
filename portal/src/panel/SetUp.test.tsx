import { expect, test, vi } from "vitest";
import type { Step } from "../api/panel";
import type { Place } from "../api/managed";
import { answering, button, choose, gone, main, menu, open, press, proven, sees, type } from "./inTest";

const sample = async () => ({ ...(await import("../api/sample/begin")), state: (await import("../api/sample/state")).sampleState });
/** A Nora who is new, as the page behind the set-up link leaves her. */
async function anew() { await proven(); (await sample()).beginSession({ secret: "x", ceremony: "c", credential: {} } as never); }
const NAMES = ["Your passkey", "A model", "A second model", "A group", "A chat account for Nora", "Your own chat account", "A room", "Her first answer"];
const states = () => Object.fromEntries([...main().querySelectorAll(".cp-steps > li")].map((li) => [li.querySelector(".cp-step b, .cp-over")!.textContent, li.querySelector(".cp-step .st")!.textContent]));
const now = () => main().querySelector("[aria-current=step]"), doing = () => main().querySelector(".cp-doing")!, on = () => now()?.querySelector(".cp-over")?.textContent;
const left = () => main().querySelector(".cp-left")!.textContent;
/** The steps as they are but for these. `atHost`: those that nothing here does. */
async function having(more: Partial<Record<Step["id"], Step["state"]>>, atHost: Step["id"][] = []) {
  const { KEEPS } = await sample();
  return answering(({ steps }) => ({ steps: () => ({ complete: true, items: steps().items.map((s) => { const state = more[s.id] ?? "done"; return { ...s, state, keeps: state === "done" ? [] : KEEPS[s.id], at_host: atHost.includes(s.id) }; }) }) }));
}

test("a new Nora's steps stand in their order, the first that is left is open, and whoever comes back goes on there", async () => {
  await anew();
  await open("set-up");
  expect([Object.keys(states()), on(), left()]).toEqual([NAMES, "A model", "7 steps are left."]);
  expect(main().querySelectorAll(".cp-doing")).toHaveLength(1);
  // Each has an address of its own, whether it is the next one or not.
  expect([...main().querySelectorAll(".cp-over")].map((a) => a.getAttribute("href"))).toEqual(["model", "second_model", "group", "account", "own_account", "room", "answer"].map((s) => `/panel/set-up/${s}`));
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
  // She runs without one, so it doesn't wait for a start that somebody has to make.
  expect(main().querySelector("[data-setting='llm.model'] .cp-ask")!.textContent).toContain("she starts anew by herself, and is away for some seconds.");
  expect(doing().querySelector(".cp-noted")).toBeNull();
  await press(button(main().querySelector("[data-setting='llm.model']")!, "Save"));
  await sees(() => expect([on(), doing().querySelector(".cp-doing > .cp-noted")?.textContent]).toEqual(["A model", expect.stringContaining("She starts anew with this model by herself.")]));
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
  await sees(() => expect([states()["Your own chat account"], left()]).toEqual(["Put aside", "Put aside: Your own chat account. 6 steps are left."]));
  // The next one is open now, though the address is still that of the one before, which opens when it is asked for.
  expect([on(), document.activeElement?.textContent]).toEqual(["A model", "A model"]);
  await press([...main().querySelectorAll(".cp-over")].find((a) => a.textContent === "Your own chat account"));
  expect([on(), left(), button(doing(), "Take it up again")?.disabled]).toEqual(["Your own chat account", "6 steps are left.", false]);
  await gone();
  await open("instance");
  const again = [...main().querySelectorAll("a")].find((a) => a.getAttribute("href") === "/panel/set-up/own_account");
  expect(again?.textContent).toBe("Take it up again Your own chat account");
  expect(again?.closest("li")!.textContent).toContain("Until then this isn't possible: being known to her in a chat.");
  // What runs here is told to whoever looks after her, also while there is no group yet.
  await sees(() => expect(main().textContent).toContain("8.1.0"));
  await gone();
  await open("set-up", { item: "own_account" });
  expect(doing().querySelector("input")).toBeNull();
  await press(button(doing(), "Take it up again"));
  await sees(() => expect(states()["Your own chat account"]).toBe("Still to do"));
  expect(on()).toBe("Your own chat account");
});

test("while she starts anew with her first model that is said, and no more once she should have", async () => {
  const { nowMs } = await import("../now"), both = (ago: number) => answering(({ steps, settings }) => ({
    steps: () => ({ complete: true, items: steps().items.map((s) => ({ ...s, state: s.id === "model" ? "open" : "done" })) }),
    settings: () => { const all = settings(); return { ...all, items: all.items.map((s) => (s.id.startsWith("llm.") ? { ...s, applies: "at_once", changed_at: new Date(nowMs() - ago).toISOString() } : s)) }; },
  }));
  await both(3_000);
  // By her own clock, whatever that of this device says: here it is days ahead of hers.
  await open("set-up", { real: () => null });
  await sees(() => expect(doing().querySelector(".cp-noted")?.textContent).toContain("She starts anew with this model by herself."));
  await gone();
  await both(300_000);
  vi.resetModules();
  await open("set-up");
  await sees(() => expect(doing().querySelector(".note.bad")?.textContent).toContain("She should run with this model by now, and doesn't yet."));
  expect(doing().querySelector(".cp-noted")).toBeNull();
});

test("while she can't be asked it is not said that nothing has to be done, and after two minutes where to look", async () => {
  const { nowMs } = await import("../now");
  let away = false;
  await answering(({ steps, settings }) => ({
    steps: () => { if (away) throw new Error("no line"); return { complete: true, items: steps().items.map((s) => ({ ...s, state: s.id === "model" ? "open" : "done" })) }; },
    settings: () => { const all = settings(); return { ...all, items: all.items.map((s) => (s.id.startsWith("llm.") ? { ...s, applies: "at_once", changed_at: new Date(nowMs() - 3_000).toISOString() } : s)) }; },
  }));
  await open("set-up");
  await sees(() => expect(doing().querySelector(".cp-noted")?.textContent).toContain("nothing else has to be done"));
  away = true;
  const said = () => doing().querySelector(".cp-doing > [role=status]:is(.note, .soft)");
  await sees(() => expect([said()?.textContent, said()?.className, doing().querySelector(".cp-noted")]).toEqual(["She isn't answering right now. She may be starting anew with this model.", "small soft", null]));
  const real = Date.now;
  vi.spyOn(Date, "now").mockImplementation(() => real() + 130_000);
  await sees(() => expect([said()?.textContent, said()?.className]).toEqual(["She isn't answering yet. On her own machine it can be seen why.", "note bad"]));
  // She is there again, and says herself how it stands.
  away = false;
  vi.mocked(Date.now).mockRestore();
  await sees(() => expect(doing().querySelector(".cp-noted")).not.toBeNull());
});

test("a Nora who has a model and whose key is paused is not said to start anew", async () => {
  await answering(({ steps, connections }) => ({
    steps: () => ({ complete: true, items: steps().items.map((s) => ({ ...s, state: s.id === "model" ? "open" : "done" })) }),
    connections: () => { const all = connections(); return { ...all, items: all.items.map((c) => (c.id === "models.openrouter" ? { ...c, state: "paused" } : c)) }; },
  }));
  await open("set-up");
  expect([doing().querySelectorAll("[data-setting]").length, doing().textContent!.includes("Paused"), doing().querySelector(".cp-noted, .note.bad")]).toEqual([2, true, null]);
});

test("what is written to her before she has a model waits for one, and is answered once she runs with it", async () => {
  await anew();
  const { sampleSay, sampleLines } = await import("../api/sample/proposed"), { state } = await sample(), { announce } = await import("../api/sample/state");
  const { line } = sampleSay({ id: "early", text: "Hello?" })!, how = () => sampleLines(null).items.find((l) => l.id === line)?.answer;
  await new Promise((go) => setTimeout(go, 6_000));
  expect(how()).toEqual({ state: "waiting", step: null, waits_for: "model" });
  state.lacksModel = false;
  announce("manage");
  await sees(() => expect(how()).toMatchObject({ state: "working", waits_for: null }));
});

test("a step that is done elsewhere, in a chat or by somebody else, is seen without asking again", async () => {
  await anew();
  const { client } = await open("set-up", { item: "own_account" }), read = () => client.getQueryState(["managed", "places"])!.dataUpdatedAt, before = read();
  (await sample()).state.claimed = true;
  await sees(() => expect([states()["Your own chat account"], left()]).toEqual(["Done", "Done: Your own chat account. 6 steps are left."]));
  // Whatever did it may have changed the rest as well.
  await sees(() => expect(read()).toBeGreaterThan(before));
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

test("each step that is left says what isn't possible until then, and one that is done says nothing of it", async () => {
  await having({ model: "open", second_model: "open", account: "aside", answer: "open" });
  await open("set-up");
  const notes = [...main().querySelectorAll(".cp-steps > li")].map((li) => [li.querySelector(".cp-step b, .cp-over")!.textContent, li.querySelector(".cp-step .soft:not(.st)")?.textContent]);
  expect(Object.fromEntries(notes)).toMatchObject({
    "Your passkey": undefined, "A model": "She thinks with it. Until then this isn't possible: getting an answer from her.",
    "A second model": "It checks what she learns before she keeps it. Until then this isn't possible: keeping what has to be checked first.",
    "A chat account for Nora": "Where people write to her. Until then this isn't possible: writing to her in private, telling her which chat account is yours, having her in a group chat.",
    "Her first answer": "Write something to her. Once she answers, everything it takes is there.",
  });
});

test.each<Step["id"]>(["group", "own_account", "room", "model", "second_model", "account"])("the step of %s that nothing here does yet says where it is done, asks for nothing and can only wait", async (id) => {
  await having({ [id]: "open" }, [id]);
  await open("set-up");
  expect([doing().querySelector("p")!.textContent, doing().querySelectorAll("p").length, [...doing().querySelectorAll("button, input, a")].map((x) => x.textContent)]).toEqual(["The web app can't do this yet. It is done with the files on her own machine, and this page sees it then.", 1, ["Put it aside"]]);
});

test("a step is put aside and taken up again only by whoever may do it", async () => {
  await having({ model: "aside", group: "open", own_account: "aside" }, ["group"]);
  for (const [item, actions, may] of [["model", ["manage_credentials"], false], ["model", ["manage_settings"], true], ["own_account", ["manage_settings"], true], ["group", ["manage_settings"], false], ["group", ["delegate"], true]] as const) {
    await open("set-up", { item, places: only(...actions) });
    expect([item, actions, doing().querySelector("button") !== null]).toEqual([item, actions, may]);
    await gone();
  }
  await open("set-up");
});

test("her set-up is asked for only by whoever manages something of the whole of her", async () => {
  await having({ model: "open" });
  const { client } = await open("overview", { places: (all) => all.filter((x) => x.kind !== "instance") });
  expect([client.getQueryState(["managed", "panel", "steps"])?.dataUpdatedAt ?? 0, menu().includes("Set up")]).toEqual([0, false]);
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
  const asked: string[] = [];
  vi.resetModules();
  await open("set-up", { places: only("manage_credentials"), real: (url) => { asked.push(url.pathname); return null; } });
  expect([doing().textContent, asked.includes("/v1/management/set-up-steps"), asked.includes("/v1/management/settings")]).toEqual([expect.stringContaining("Write to Nora"), true, false]);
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
  expect([...doing().querySelectorAll(".cp-reach li b")].map((b) => b.textContent)).toContain("@nora_sample_bot");
  expect([doing().querySelector(".cp-say")!.textContent!.replace("Copy", ""), button(doing(), "Go on")!.disabled]).toEqual(["!!!link", true]);
});

test.each([["nonsense", "She knows no such code."], ["taken", "Nora knows this account as somebody's already."], ["shut", "This account was shut out of something here"], ["twice", "This may be an account that Nora knows by its other address"]])("the code %s is refused with its reason, and another can be typed", async (code, reason) => {
  await writes();
  await brings(code);
  await sees(() => expect(why()).toContain(reason));
  expect(doing().querySelector<HTMLInputElement>(CODE)!.value).toBe(code);
  await type(doing().querySelector(CODE), "7k2m-9qxd");
  expect(why()).toBeUndefined();
});

test("where her account isn't known the platform is named, and where nothing can be waited for no code is asked for", async () => {
  const sample = await import("../api/sample/begin");
  let until: string | null = new Date(Date.now() + 600_000).toISOString();
  vi.doMock("../api/sample/begin", () => ({ ...sample, awaitAccount: () => ({ until, reach: [{ platform: "signal", account: null }] }) }));
  vi.resetModules();
  await writes();
  expect([...doing().querySelectorAll(".cp-reach li span")].map((x) => x.textContent)).toEqual(["Signal", ""]);
  await gone();
  until = null;
  await open("set-up");
  await press(button(doing(), "I'm about to write to her"));
  await sees(() => expect(doing().textContent).toContain("The time for it is over."));
  vi.doUnmock("../api/sample/begin");
  expect(doing().querySelector(CODE)).toBeNull();
});

test.each([["account_held", "You have a chat account here already."], ["linking_not_set_up", "This Nora gives no codes yet."], ["not_allowed", "Only somebody who looks after something of Nora's can do this."]])("why nobody is waited for is said: %s", async (reason, says) => {
  const sample = await import("../api/sample/begin");
  vi.doMock("../api/sample/begin", () => ({ ...sample, awaitAccount: () => ({ reason }) }));
  vi.resetModules();
  await having({ own_account: "open" });
  await proven();
  await open("set-up");
  vi.doUnmock("../api/sample/begin");
  await press(button(doing(), "I'm about to write to her"));
  await sees(() => expect(why()).toContain(says));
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

test("where she takes no words said in a room the step leads to adding it by its id", async () => {
  const sample = await import("../api/sample/registry");
  vi.doMock("../api/sample/registry", () => ({ ...sample, registered: (all: Place[]) => sample.registered(all).map(({ words_inside: _, ...x }) => x) }));
  vi.resetModules();
  await having({ room: "open" });
  await open("set-up");
  vi.doUnmock("../api/sample/registry");
  expect([doing().querySelector(".cp-say"), doing().textContent, doing().querySelector("a")!.getAttribute("href")]).toEqual([null, expect.stringContaining("Then tell Nora which room it is."), "/panel/rooms/new"]);
});

test("of several services the step opens the one that is being tried, whoever tries it", async () => {
  const { forgetConnections, beginConnecting, connections } = await import("../api/sample/connections");
  forgetConnections();
  await answering(({ steps }) => ({ steps: () => ({ complete: true, items: steps().items.map((s) => ({ ...s, state: s.id === "account" ? "open" : "done" })) }) }));
  beginConnecting({ id: crypto.randomUUID(), kind: "give_credential", subject: "discord", values: { token: "a-token-1" }, revision: connections().items.find((c) => c.id === "discord")!.revision }, "person-theo");
  await open("set-up", { item: "account" });
  await sees(() => expect(doing().querySelector(".cp-give h2")?.textContent).toMatch(/^Connecting Discord$|^Whose account is it\?$/));
});
