import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import type { Place } from "../api/managed";
import type { Connection } from "../api/panel";
import { addressOfWay } from "./Connections";
import { priceName } from "./names";
import { answering, box, button, controls, gone, main, open, press, proven, sees, standing, type } from "./inTest";

const field = () => main().querySelector<HTMLInputElement>("form input");
const said = () => main().querySelector(".note:is([role=status], [role=alert])")?.textContent;
/** What stands beside the rest: how the connection is. */
const facts = () => Object.fromEntries([...main().querySelectorAll("aside dl > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent]));
const acts = () => [...main().querySelectorAll(".cp-acts li")].map((li) => li.querySelector("b")!.textContent);
const one = (item: string, more: Parameters<typeof open>[1] = {}) => open("connections", { item, ...more });
/** Gives a credential, as somebody who proved who they are. */
async function give(text: string) { await proven(); await type(field(), text); await press(button(main(), "Try it")); }
/** What is asked once more, and what is then pressed there. */
const asked = () => document.querySelector("[role=alertdialog]");
async function sure(name: string) { await press(button(main(), name)); await sees(() => expect(asked()).not.toBeNull()); return { says: Object.fromEntries([...asked()!.querySelectorAll("dl > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent!])), go: () => press(button(asked()!, name)) }; }
const demo = async () => (await import("../api/demo")).demo;
/** The sample with something else about one of its connections. */
const having = (id: string, more: Partial<Connection>) => answering(({ connections }) => ({ connections: () => { const all = connections(); return { ...all, items: all.items.map((c) => (c.id === id ? { ...c, ...more } : c)) }; } }));

/** The rows of the table, and what one of them goes by. */
const rows = () => [...main().querySelectorAll("tbody tr:not([data-group])")];
const calls = (row: Element) => row.querySelector("th a")!.textContent!;
const way = (name: string) => rows().find((row) => calls(row) === name)!;
/** What a row has in one column, by the name over it. */
const under = (row: Element, column: string) => row.children[[...main().querySelectorAll("thead th")].findIndex((th) => th.textContent === column)];
/** Its rows by what stands over them. */
const bodies = () => Object.fromEntries([...main().querySelectorAll("tbody")].map((body) => [body.querySelector("th[scope=rowgroup]")!.textContent, [...body.querySelectorAll("tr:not([data-group])")].map(calls)]));

/* the list */

test("a chat that no longer lets her in and a key that is refused stand first, and each leads to where it is mended", async () => {
  await standing({ telegram: "needs_you", google_maps: "needs_you" });
  await open("connections");
  expect([bodies()["Where people reach her"]![0], bodies()["What she works with"]![0]]).toEqual(["Telegram", "Google Maps"]);
  expect([...main().querySelectorAll(".cp-do")].map((d) => [d.textContent, d.closest("tr")!.querySelector("a")!.getAttribute("href")])).toEqual([
    ["What is written on Telegram doesn't reach her, and she can't answer there. Connect again", "/panel/connections/telegram"], ["The service no longer takes her key, so she can't use it. Give a new key", "/panel/connections/google-maps"],
  ]);
});

test("of each it is told whose account it is, since when there is a key and by whom, and those that are not connected stand apart", async () => {
  await open("connections");
  expect([...main().querySelectorAll("thead th")].map((th) => th.textContent)).toEqual(["Service", "State", "Since", "Account", "Key", "Last message"]);
  expect([way("Telegram").textContent, way("Google Maps").textContent]).toEqual([expect.stringContaining("@nora_sample_bot"), expect.stringMatching(/Given .*, by Theo/)]);
  expect(bodies()["Not connected"]).toEqual(["Anthropic", "Exa", "Threads"]);
  expect(bodies()["Not connected"]!.map((name) => way(name).querySelector(".cp-go")!.textContent)).toEqual(["Connect", "Connect", "Connect"]);
  expect(controls()).toEqual([]);
});

test("the address of a service that Nora doesn't know says so and leads back", async () => {
  await one("myspace");
  await sees(() => expect(main().textContent).toContain("Nora knows no service by this name."));
  expect([main().querySelector(".cp-back-to")!.getAttribute("href"), box.querySelector(".cp-menu [aria-current]")!.textContent, controls()]).toEqual(["/panel/connections", "Connections", []]);
});

/* a credential that is given */

test("a credential is in the one request and nowhere else: not on the page, in no store, in no cache and in no address", async () => {
  const { client } = await one("telegram"), { api } = await import("../api/client"), SECRET = "7311:abcDEF-ghi";
  const post = vi.spyOn(api, "POST"), logged = (["log", "info", "warn", "error"] as const).map((how) => vi.spyOn(console, how));
  await press(button(main(), "Replace"));
  expect([field()!.value, field()!.type, field()!.autocomplete]).toEqual(["", "password", "off"]);
  await give(SECRET);
  await sees(() => expect(said()).toBe("It works. She is @nora_sample_bot on Telegram now."));
  const holds = (what: unknown) => JSON.stringify(what, (_, v: unknown) => (typeof v === "function" ? undefined : v))?.includes(SECRET) ?? false;
  const everywhere = () => [holds(client.getQueryCache().getAll().map((q) => [q.queryKey, q.state])), holds(client.getMutationCache().getAll().map((m) => m.state)), holds({ ...localStorage }), holds({ ...sessionStorage }), location.href.includes(SECRET), document.documentElement.outerHTML.includes(SECRET), [...document.querySelectorAll("input")].some((i) => i.value.includes(SECRET)), logged.some((l) => holds(l.mock.calls))];
  expect(everywhere()).toEqual(Array(8).fill(false));
  expect(post.mock.calls.filter(([, init]) => holds(init))).toHaveLength(1);
});

test("what was typed is gone when the page is left, and nothing asks for it back", async () => {
  await one("exa");
  await type(field(), "half-typed");
  await gone();
  await one("exa");
  expect(field()!.value).toBe("");
});

test("one that is refused is said so with the reason, its field is empty again, and the one in use works on", async () => {
  await one("telegram");
  await press(button(main(), "Replace"));
  await give("wrong-token");
  await sees(() => expect([said(), !!field()]).toEqual(["Telegram doesn't take it. It was removed. The one she had works on.", true]));
  expect([field()!.value, main().querySelector(".cp-top")!.textContent]).toEqual(["", expect.stringContaining("Works")]);
});

test("one of another account is refused by the name of that account", async () => {
  await one("discord");
  await press(button(main(), "Replace"));
  await give("other-token");
  await sees(() => expect(said()).toContain("It belongs to @another_bot, and not to the account she had, so it was removed."));
});

test("what can't be a token is not sent", async () => {
  const { api } = await import("../api/client");
  await one("telegram");
  await press(button(main(), "Replace"));
  const post = vi.spyOn(api, "POST");
  await give("two words");
  expect([main().querySelector("form [role=alert]")!.textContent, field()!.getAttribute("aria-invalid"), post.mock.calls.length]).toEqual(["A token is one word of at least 8 characters, without a space. Paste all of it.", "true", 0]);
  expect(document.activeElement).toBe(field());
});

test("whose account it is is shown before it counts, and nothing counts when that is not hers", async () => {
  await one("threads");
  await give("a-token-1");
  await sees(() => expect(main().querySelector(".cp-account")?.textContent).toBe("@nora.sample"));
  expect([facts().Account, main().querySelector(".cp-top")!.textContent!.includes("Works"), button(main(), "Yes, that is hers")!.disabled]).toEqual([undefined, false, false]);
  await press(button(main(), "No, leave it"));
  // The field is there again once the list was read, which is a moment later.
  await sees(() => expect([said(), field()?.value]).toEqual(["It was stopped. Nothing was changed.", ""]));
  expect(facts().Account).toBeUndefined();
  await give("a-token-1");
  await sees(() => expect(button(main(), "Yes, that is hers")).toBeDefined());
  await press(button(main(), "Yes, that is hers"));
  // Whose it is stands in the list, which is read a moment later.
  await sees(() => expect([said(), facts().Account]).toEqual(["It works. She is @nora.sample on Threads now.", "@nora.sample"]));
});

test("while the list still tells of a try that has ended nothing is said to be done on her own machine", async () => {
  let slow = false;
  const connections = (await import("../api/panel")).panel.connections as { queryFn: unknown }, read = connections.queryFn as () => Promise<unknown>;
  // Longer than it takes to see that the try has ended.
  connections.queryFn = async () => { if (slow) await new Promise((go) => setTimeout(go, 4_000)); return read(); };
  await one("threads");
  const seen = new Set<string>(), watch = new MutationObserver(() => { if (said()) seen.add(main().textContent!.includes("on her own machine") ? "a false word" : field() ? "the field" : "not yet"); });
  await give("a-token-1");
  await sees(() => expect(button(main(), "No, leave it")).toBeDefined());
  watch.observe(document.body, { childList: true, subtree: true, characterData: true });
  slow = true;
  await press(button(main(), "No, leave it"));
  await sees(() => expect(field()).not.toBeNull());
  watch.disconnect();
  expect([...seen]).toEqual(["not yet", "the field"]);
});

test("where somebody else changed it first what was given is gone from the field, and theirs works on", async () => {
  await one("telegram");
  await press(button(main(), "Replace"));
  (await demo()).next.set("first");
  await give("a-token-1");
  await sees(() => expect(said()).toContain("Somebody else changed this connection meanwhile."));
  expect([field()!.value, main().querySelector(".cp-top")!.textContent]).toEqual(["", expect.stringContaining("Works")]);
});

test("where no answer came it is looked for by its id, and what was given is not sent again", async () => {
  // The list tells nothing of it yet.
  await having("exa", { trying: null });
  const { api } = await import("../api/client");
  await one("exa");
  await proven();
  const post = api.POST.bind(api) as (...of: unknown[]) => Promise<unknown>;
  const lost = vi.spyOn(api, "POST").mockImplementation((async (...of: unknown[]) => { await post(...of); throw new TypeError("no line"); }) as never);
  await type(field(), "a-key-123");
  await press(button(main(), "Try it"));
  await sees(() => expect(said()).toBe("It works."));
  expect(lost).toHaveBeenCalledTimes(1);
});

/** Somebody else gives one a credential. */
async function theirs(subject: string, value: string) {
  const { beginConnecting, connections } = await import("../api/sample/connections"), id = crypto.randomUUID(), at = connections().items.find((c) => c.id === subject)!;
  await act(async () => { beginConnecting({ id, kind: "give_credential", subject, values: { [at.asks[0]!]: value }, revision: at.revision }, "person-theo"); });
  return id;
}
/** All that the page says of how one ended, for as long as it is looked at. */
function hears() {
  const all = new Set<string>(), look = () => { const now = said(); if (now) all.add(now); }, watch = new MutationObserver(look);
  watch.observe(document.body, { childList: true, subtree: true, characterData: true });
  return () => { watch.disconnect(); return [...all]; };
}

test("one is tried at a time, and whoever else comes sees how it stands and can stop it", async () => {
  await one("exa");
  await proven();
  await theirs("exa", "a-key-123");
  await sees(() => expect(main().querySelector(".cp-give h2")?.textContent).toBe("Connecting Exa"));
  expect(field()).toBeNull();
  // The keyboard goes on where that stood, and is not lost with what was pressed.
  button(main(), "Stop")!.focus();
  await press(button(main(), "Stop"));
  await sees(() => expect([said(), !!field()]).toEqual(["It was stopped. Nothing was changed.", true]));
  await sees(() => expect(main().querySelector(".cp-one-way > div")!.contains(document.activeElement)).toBe(true));
});

test("how one ended that somebody else tried is told to them alone, so the page is read again and says nothing of its own", async () => {
  await one("exa");
  for (const [value, state] of [["a-wrong-one", "Off, not set up"], ["a-key-123", "Off, not used yet"]] as const) {
    const heard = hears();
    await theirs("exa", value);
    await sees(() => expect(main().querySelector(".cp-give h2")?.textContent).toBe("Connecting Exa"));
    await sees(() => expect([main().querySelector(".cp-give h2")?.textContent === "Connecting Exa", main().querySelector(".cp-top")!.textContent]).toEqual([false, expect.stringContaining(state)]));
    expect(heard()).toEqual([]);
  }
});

test("a yes to what somebody else tried is followed by its own id, and what came of it is said", async () => {
  await one("threads");
  await proven();
  const id = await theirs("threads", "a-token-1"), { api } = await import("../api/client"), get = api.GET.bind(api) as (...of: unknown[]) => Promise<{ data?: { payload: { outcome: string } } }>;
  // That she has done it is told a while after it ended what was tried.
  let late = 2;
  const asked = vi.spyOn(api, "GET").mockImplementation((async (path: string, init: { params?: { path?: { id: string } } }) => {
    const came = await get(path, init), of = init?.params?.path?.id;
    return path === "/v1/management/operations/{id}" && of !== id && came.data?.payload.outcome === "complete" && late-- > 0 ? { ...came, data: { ...came.data, payload: { ...came.data.payload, outcome: "pending" } } } : came;
  }) as never);
  await sees(() => expect(main().querySelector(".cp-account")?.textContent).toBe("@nora.sample"));
  // She takes note of it first, and what was tried has ended by when it is done.
  (await demo()).next.set("slow");
  await press(button(main(), "Yes, that is hers"));
  await sees(() => expect(said()).toBe("It works. She is @nora.sample on Threads now."));
  const looked = new Set((asked.mock.calls as unknown as [string, { params: { path: { id: string } } }][]).filter(([path]) => path === "/v1/management/operations/{id}").map(([, init]) => init.params.path.id));
  expect([looked.has(id), looked.size]).toEqual([true, 2]);
});

test("whoever can do nothing with what is being tried is told that there is something, and not that it is done elsewhere", async () => {
  const keys = (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x));
  await one("threads", { places: keys });
  expect(main().textContent).toContain("It is done on her own machine.");
  const id = await theirs("threads", "a-token-1");
  await sees(() => expect(main().querySelector(".cp-one-way > div")!.textContent).toBe("Something is being tried for Threads just now. Nothing else can be given until that has ended."));
  expect([controls(), main().querySelector(".cp-acts")]).toEqual([[], null]);
  // The sample tells them no more than Nora does.
  const { connections, lookConnecting } = await import("../api/sample/connections"), { being_tried: tried, trying, revision } = connections().items.find((c) => c.id === "threads")!;
  expect([tried, trying, await lookConnecting(id), revision]).toEqual([true, null, null, expect.stringMatching(/^[0-9a-f]{32}$/)]);
});

/* what is done with one */

test("ending one says what stops, what stays and what it takes to come back, and is done only once that was read", async () => {
  await one("telegram");
  await proven();
  expect((await sure("Disconnect")).says).toEqual({
    "What stops": "Nobody can reach her on Telegram. Sign-in codes and private messages no longer go out there, and what is written meanwhile may reach her late or never.",
    "What stays": "Her rooms, what she remembers and who may do what. She also keeps which account it was, and takes back only that one.",
    "To come back": "She needs a token of the same account again. The one she has is removed.",
  });
  await press(button(asked()!, "Leave it as it is"));
  expect(main().querySelector(".cp-top")!.textContent).toContain("Works");
  await (await sure("Disconnect")).go();
  await sees(() => expect([main().querySelector(".cp-top")!.textContent, !!field(), facts().Token]).toEqual([expect.stringContaining("Off, not set up"), true, undefined]));
});

test("one that a phone was linked to needs that phone again, and the only provider of her model leaves her without an answer for anybody", async () => {
  await one("signal");
  expect((await sure("Disconnect")).says["To come back"]).toBe("The phone with her Signal has to scan a code.");
  await gone();
  await one("openrouter");
  expect((await sure("Disconnect")).says["What stops"]).toBe("She can't answer anybody.");
});

test("the last chat she is in is said to be the last", async () => {
  await standing({ whatsapp: "paused", signal: "not_set_up", instagram: "not_set_up", discord: "not_set_up" });
  await one("telegram");
  expect((await sure("Pause")).says["What stops"]).toContain("It is the only chat she is in now, so people reach her in the web app alone.");
});

test("a paused one goes on, and the keyboard stays where that was pressed", async () => {
  await one("telegram");
  await proven();
  await (await sure("Pause")).go();
  await sees(() => expect(acts()[0]).toBe("Go on"));
  expect(main().querySelector(".cp-one-way > div")!.contains(document.activeElement)).toBe(true);
  await press(button(main(), "Go on"));
  await sees(() => expect(acts()).toEqual(["Give a new token", "Pause", "Disconnect"]));
});

test("where somebody else changed it first that is said, and nothing of theirs is lost", async () => {
  await one("telegram");
  await proven();
  (await demo()).next.set("first");
  await (await sure("Disconnect")).go();
  await sees(() => expect(main().querySelector("[role=alert]")?.textContent).toContain("Somebody else changed this connection meanwhile."));
  expect(main().querySelector(".cp-top")!.textContent).toContain("Works");
});

test("what Nora has only taken note of is on its way, and not done", async () => {
  await one("telegram");
  await proven();
  (await demo()).next.set("slow");
  const { go } = await sure("Pause");
  await go();
  await sees(() => expect(main().querySelector(".cp-noted")?.textContent).toContain("On its way."));
  expect(main().querySelector(".cp-top")!.textContent).toContain("Works");
  await sees(() => expect(main().querySelector(".cp-top")!.textContent).toContain("Off, paused"));
});

test("without fresh proof nothing is tried, and it goes on by itself once somebody proved who they are", async () => {
  const { sampleState } = await import("../api/sample/state");
  await one("exa");
  sampleState.signedInAgain = false;
  await type(field(), "a-key-123");
  await press(button(main(), "Try it"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  const { connections } = await import("../api/sample/connections");
  expect(connections().items.find((c) => c.id === "exa")).toMatchObject({ trying: null, state: "not_set_up" });
  await press(button(box, "Leave it as it is"));
  await sees(() => expect(box.querySelector("[role=dialog]")).toBeNull());
  expect([connections().items.find((c) => c.id === "exa")!.trying, !!field()]).toEqual([null, true]);
});

/* what Nora doesn't offer */

test("one that the host's file holds has no control and says where it is changed", async () => {
  await one("tavily");
  expect([controls(), main().textContent!.includes("What it works with stands in the file on Nora's own machine, and is changed there."), facts().Key]).toEqual([[], true, "In the file on Nora's own machine"]);
});

test("a control stands only for what Nora offers, and her first account needs somebody who may manage everything", async () => {
  await having("telegram", { offers: ["pause"] });
  await one("telegram");
  expect([acts(), controls().map((c) => c.textContent)]).toEqual([["Pause"], ["Pause"]]);
  await gone();
  // What she offers to nobody is said to be done on her own machine, and to whoever holds less that it takes more.
  const FIRST = "Her first account here is chosen by somebody who may manage everything of this Nora.", HOST = "This Nora can't change it from here. It is done on her own machine.";
  for (const [says, places] of [[HOST, undefined], [FIRST, (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x))]] as const) {
    await having("telegram", { offers: [], state: "not_set_up", bound: false, account: null, credential: null });
    await one("telegram", { ...(places && { places }) });
    expect([controls(), [FIRST, HOST].filter((x) => main().textContent!.includes(x))]).toEqual([[], [says]]);
    await gone();
  }
});

test("what the service must still allow is told with the way to it", async () => {
  await having("discord", { lacks: [{ what: "invite", url: "https://discord.example/invite" }, { what: "messages", url: null }] });
  await one("discord");
  const lacking = [...main().querySelectorAll("section .cp-acts li")].map((li) => [li.querySelector("b")!.textContent, li.querySelector("a")?.getAttribute("href")]);
  expect(lacking).toEqual([["She is in no server yet", "https://discord.example/invite"], ["She can't read what is written", undefined]]);
});

const BAD = "javascript:alert(1)//https://discord.example";
test.each([BAD, "http://discord.example/invite", "//discord.example", "not an address"])("an address of a service that no browser opens safely is there to read and leads nowhere: %s", async (url) => {
  await having("discord", { lacks: [{ what: "invite", url }] });
  await one("discord");
  const lacking = main().querySelector("section .cp-acts li")!;
  expect([lacking.querySelector("a"), lacking.textContent]).toEqual([null, expect.stringContaining(`This isn't an address that a browser opens safely, so it leads nowhere: ${url}`)]);
});

test("nobody is sent to sign in at an address that a browser doesn't open safely", async () => {
  await having("threads", { way: "sign_in", kind: "positions", offers: ["connect"], state: "not_set_up" });
  const sample = await import("../api/sample/connections");
  vi.doMock("../api/sample/connections", () => ({ ...sample, beginConnecting: (...asked: Parameters<typeof sample.beginConnecting>) => ({ ...sample.beginConnecting(...asked), url: BAD }) }));
  vi.resetModules();
  await one("threads");
  vi.doUnmock("../api/sample/connections");
  const went = vi.spyOn((await import("../gate/Provider")).leaving, "to").mockImplementation(() => {});
  await proven();
  await press([...main().querySelectorAll("button")].find((b) => b.textContent!.startsWith("Go to")));
  await sees(() => expect(main().querySelector("[role=alert]")?.textContent).toBe(`This isn't an address that a browser opens safely, so it leads nowhere: ${BAD}`));
  expect(went).not.toHaveBeenCalled();
});

test("a key that was only not turned away is not said to work, and what nothing uses yet leads to where it is chosen", async () => {
  await one("anthropic");
  await give("a-key-123");
  await sees(() => expect(said()).toBe("Anthropic didn't turn the key away. Whether it works shows once she uses it."));
  // The way there shows once the list was read again and nothing is being tried, which can be after the answer.
  await sees(() => expect([main().querySelector(".cp-top .st")?.textContent, main().querySelector(".note:not([role]) a")?.getAttribute("href")]).toEqual(["Off, not used yet", "/panel/behaviour/model-provider"]));
});

test("one that her settings use without a key is a fault, and one that nothing uses is not", async () => {
  await having("exa", { used: true });
  await one("exa");
  expect([main().querySelector(".cp-top .st")!.textContent, main().querySelector(".note.bad")!.textContent, !!field()]).toEqual(["Needs you", "Her settings use it, but she has no key for it. So she gets no answer there.", true]);
  await gone();
  vi.doUnmock("../api/sample/panel");
  vi.resetModules();
  await one("exa");
  expect([main().querySelector(".cp-top .st")!.textContent, main().querySelector(".note.bad")]).toEqual(["Off, not set up", null]);
});

/* a code to scan */

test("a code is drawn for the page that asked for it, and it goes once the phone is linked", async () => {
  await one("whatsapp");
  await proven();
  await press(button(main(), "Show the code"));
  await sees(() => expect(main().querySelector(".qr")?.getAttribute("aria-label")).toBe("Code to scan with WhatsApp"));
  await sees(() => expect(main().querySelector(".cp-give [role=status]")?.textContent).toBe("Scanned. WhatsApp is linking."));
  expect(main().querySelector(".qr")).toBeNull();
  await sees(() => expect(said()).toBe("It works. She is … 5530 on WhatsApp now."));
});

test("a code that another page asked for is not drawn here, for its key is held there", async () => {
  await one("whatsapp");
  await proven();
  const [{ beginConnecting, connections }, { makeKey }] = await Promise.all([import("../api/sample/connections"), import("../manage/sealed")]), { key } = await makeKey();
  await act(async () => { beginConnecting({ id: crypto.randomUUID(), kind: "link_account", subject: "whatsapp", key, revision: connections().items.find((c) => c.id === "whatsapp")!.revision }); });
  await sees(() => expect(main().querySelector(".cp-give [role=status]")?.textContent).toBe("The code is shown on the page where this was begun."));
  expect(main().querySelector(".qr")).toBeNull();
});

/* as Nora serves them herself: her first release of it takes keys and Telegram's token, and leaves phones and sign-ins to her own machine */

type Outside = Schemas["OutsideConnection"];
const plain: Outside = { id: "", kind: "chat", name: "", way: "paste", asks: [], account: null, bound: false, state: "unknown", since: null, last_written_at: null, credential: null, used: true, at_host: false, being_tried: false, offers: [], trying: null, revision: "", reason: null, health_part: null };
const HELD = { at_host: true, bound: true, credential: { since: null, by: null } };
const SERVED: Outside[] = [
  { ...plain, id: "telegram", name: "Telegram", asks: ["token"], bound: true, account: "@nora_bot", state: "connected", since: "2026-12-20T08:00:00Z", credential: { since: "2026-12-20T08:00:00Z", by: { id: "person-theo", name: "Theo" } }, offers: ["replace", "pause", "disconnect"], revision: "r1" },
  { ...plain, ...HELD, id: "discord", name: "Discord", asks: ["token"], state: "connected", since: "2026-12-20T08:00:00Z" },
  { ...plain, ...HELD, id: "whatsapp", name: "WhatsApp", way: "scan", account: "… 5530", state: "needs_you", since: "2026-12-28T05:00:00Z", offers: ["relink"] },
  { ...plain, ...HELD, id: "signal", name: "Signal", way: "scan", state: "connected", since: "2026-12-20T08:00:00Z" },
  { ...plain, id: "instagram", name: "Instagram", way: "host", state: "not_set_up", used: false },
  { ...plain, id: "models.openrouter", kind: "models", name: "openrouter", asks: ["key"], state: "connected", credential: { since: "2026-12-20T08:00:00Z", by: null }, offers: ["replace", "pause", "disconnect"] },
  { ...plain, id: "exa", kind: "search", name: "Exa", asks: ["key"], state: "not_set_up", used: false, offers: ["connect"] },
  { ...plain, id: "life360", kind: "positions", name: "Life360", way: "sign_in", at_host: true, credential: { since: null, by: null } },
];
/** A Nora who serves these, with every read of them told to `asked`. */
const serves = (asked: string[] = [], items = SERVED) => (url: URL) => {
  if (url.pathname !== "/v1/management/connections") return null;
  asked.push(url.pathname);
  return new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items, order: "declared", complete: true, next_cursor: null } }));
};

test("what Nora serves stands with whose it is, how it is held and since when", async () => {
  await open("connections", { real: serves() });
  const shown = rows().filter((row) => under(row, "Key")!.textContent !== "Doesn't apply");
  expect(shown.map((row) => [calls(row), row.querySelector(".st")!.textContent, under(row, "Key")!.textContent])).toEqual([
    ["WhatsApp", "Needs you", "Linked by a phone"], ["Telegram", "Works", expect.stringContaining("by Theo")], ["Discord", "Works", "In the file on Nora's own machine"], ["Signal", "Works", "Linked by a phone"],
    ["Life360", "Not checked", "In the file on Nora's own machine"], ["OpenRouter", "Works", expect.stringMatching(/^Given .+/)],
  ]);
  expect(bodies()["Not connected"]).toEqual(["Instagram", "Exa"]);
  // Nothing is wrong with one that is merely not set up: only what can be done from here is named.
  expect(bodies()["Not connected"]!.map((name) => way(name).querySelector(".cp-go")?.textContent)).toEqual([undefined, "Connect"]);
  expect(main().querySelector(".unserved, .note.bad")).toBeNull();
});

const stands = () => Object.fromEntries(rows().filter((w) => w.querySelector(".st")!.textContent !== "Not set up").map((w) => [calls(w), [w.querySelector(".st")!.textContent, w.querySelector(".cp-do")?.textContent]]));

test("one that is down says so with what that means and why, in the words of Health, and one that is tried does not", async () => {
  const items: Outside[] = [
    { ...plain, ...HELD, id: "life360", kind: "positions", name: "Life360", way: "sign_in", state: "not_working", since: "2026-12-28T05:00:00Z", reason: "not_answering", health_part: "positions" },
    { ...plain, id: "telegram", name: "Telegram", state: "not_working", health_part: "platform.telegram" }, { ...plain, id: "discord", name: "Discord", state: "connecting", health_part: "platform.discord" },
  ];
  await open("connections", { real: serves([], items) });
  const LOST = "She doesn't know where anybody is now. It doesn't answer, so whoever runs Nora has to look at it.";
  expect(stands()).toEqual({ Life360: ["Down", LOST], Telegram: ["Down", "What is written on Telegram doesn't reach her, and she can't answer there."], Discord: ["Not checked, connecting", undefined] });
  await gone();
  await one("life360", { real: serves([], items) });
  expect([main().querySelector(".cp-top .st")!.textContent, main().querySelector(".note.bad")!.textContent, facts()["Out since"]]).toEqual(["Down", LOST, expect.stringMatching(/./)]);
});

test("why one is out is asked of whoever has the way to mend it beside it, and of whoever runs Nora by somebody who has none", async () => {
  // Without her accounts and keys, what is seen of them is what her set-up tells.
  const sample = await import("../api/sample/manage"), out = ["unavailable", "signed_out"] as [string, string], set = sample.setupList();
  vi.doMock("../api/sample/manage", () => ({ ...sample, setupList: () => ({ ...set, payload: { ...set.payload!, items: set.payload!.items.map((s) => ({ ...s, connections: s.connections.map((c) => (c.id === "telegram" ? { ...c, state: "needs_you" } : c)) })) } }) }));
  await standing({ telegram: "needs_you", whatsapp: "needs_you" }, { parts: { "platform.telegram": out, "platform.whatsapp": out } });
  const LOST = (name: string) => `What is written on ${name} doesn't reach her, and she can't answer there. Its account was signed out`, YOURS = ". Connect it again to have it back. Connect again", THEIRS = ", so whoever runs Nora has to connect it again.";
  const others = (all: Place[]) => all.map((x) => ({ ...x, actions: x.actions.filter((a) => a !== "manage_credentials") }));
  const why = async (places?: (all: Place[]) => Place[]) => { await open("connections", places && { places }); const all = stands(); await gone(); return [all.Telegram, all.WhatsApp].map((x) => x![1]); };
  expect(await why()).toEqual([LOST("Telegram") + YOURS, LOST("WhatsApp") + YOURS]);
  expect(await why(others)).toEqual([LOST("Telegram") + THEIRS, LOST("WhatsApp") + THEIRS]);
  // Nor is the phone she had before linked again by somebody whom Nora would refuse.
  await one("whatsapp", { places: others });
  expect([button(main(), "Connect again"), main().querySelector(".note.bad")!.textContent]).toEqual([undefined, expect.stringContaining("so whoever runs Nora has to connect it again.")]);
  vi.doUnmock("../api/sample/manage");
});

test("a provider that was asked nothing yet since she started is no fault, and one that nobody can tell of is not said to be that", async () => {
  const items: Outside[] = [{ ...plain, ...HELD, id: "models", kind: "models", name: "models", reason: "not_asked", health_part: "model" }, { ...plain, id: "life360", kind: "positions", name: "Life360", way: "sign_in", health_part: "positions" }];
  await open("connections", { real: serves([], [{ ...plain, ...HELD, id: "tavily", kind: "search", name: "Tavily", state: "connected" }, ...items]) });
  // Nor does it stand before one that works, as what needs somebody does.
  expect(Object.entries(stands())).toEqual([["Life360", ["Not checked", undefined]], ["Tavily", ["Works", undefined]], ["Model provider", ["Not checked", "Whether it works shows with the next message to her."]]]);
  await gone();
  await one("models", { real: serves([], items) });
  expect([main().querySelector(".note")!.textContent, main().querySelector(".note.bad")]).toEqual(["Whether it works shows with the next message to her.", null]);
  await gone();
  // One that was given here was tried then, and may be the one after a key that was refused.
  await open("connections", { real: serves([], [{ ...items[0]!, at_host: false, credential: { since: "2026-12-28T05:00:00Z", by: null } }]) });
  expect(stands()).toEqual({ "Model provider": ["Not checked", "The key worked when it was given. Whether it still does shows with the next message to her."] });
});

test("the key that she answers with says what follows from it while it is paused, and another that is paused is as somebody wants it", async () => {
  const paused: Outside = { ...plain, id: "models.openrouter", kind: "models", name: "openrouter", asks: ["key"], state: "paused", health_part: "model", credential: { since: "2026-12-20T08:00:00Z", by: null }, offers: ["replace", "resume", "disconnect"] };
  await open("connections", { real: serves([], [paused, { ...paused, id: "models.other", name: "other", health_part: null }]) });
  const why = "Whatever she hears, she can't answer. She can again once somebody goes on with the key.";
  expect(stands()).toEqual({ OpenRouter: ["Needs you, paused", `${why} Go on with the key`], other: ["Off, paused", undefined] });
  await gone();
  await one("openrouter", { real: serves([], [paused]) });
  expect([main().querySelector(".note.bad")!.textContent, !!button(main(), "Go on")]).toEqual([why, true]);
});

test("of one that nothing watches it is said that nothing checks it, and never that it works", async () => {
  const items: Outside[] = [{ ...plain, ...HELD, id: "google_maps", kind: "maps", name: "Google Maps", state: "unwatched" }, { ...plain, ...HELD, id: "exa", kind: "search", name: "Exa", state: "unwatched", used: false }];
  await open("connections", { real: serves([], items) });
  expect(stands()).toEqual({ "Google Maps": ["Not checked", undefined], Exa: ["Off, not used yet", undefined] });
  const row = rows()[0]!;
  expect([row.querySelector(".st")!.className, under(row, "Key")!.textContent]).toEqual(["st soft", "In the file on Nora's own machine"]);
  await gone();
  await one("google-maps", { real: serves([], items) });
  expect([main().querySelector(".note")!.textContent, main().querySelector(".note.bad"), main().textContent!.includes("stands in the file on Nora's own machine, and is changed there.")]).toEqual(["Nothing checks whether it works.", null, true]);
});

test("a key that is turned away says why, and what she can't do without it where it is her model's", async () => {
  const items: Outside[] = [
    { ...plain, id: "models.openrouter", kind: "models", name: "openrouter", asks: ["key"], state: "needs_you", since: "2026-12-28T05:00:00Z", reason: "refused", health_part: "model", credential: { since: "2026-12-20T08:00:00Z", by: null }, offers: ["replace", "pause", "disconnect"] },
    { ...plain, ...HELD, id: "life360", kind: "positions", name: "Life360", way: "sign_in", state: "needs_you", reason: "refused", health_part: "positions" },
  ];
  await open("connections", { real: serves([], items) });
  const why = "Whatever she hears, she can't answer. The provider turns her key away: the key is no longer valid, it may not be used for this, or the account has run out of credit.";
  expect(stands()).toEqual({ OpenRouter: ["Needs you", `${why} Give a new key`], Life360: ["Needs you", "She doesn't know where anybody is now. It no longer accepts her key, so whoever runs Nora has to renew it. It is connected again on her own machine."] });
  await gone();
  await one("openrouter", { real: serves([], items) });
  // What was given is replaced right there.
  expect([main().querySelector(".note.bad")!.textContent, main().querySelectorAll("input[type=password]").length]).toEqual([why, 1]);
  await gone();
  // The provider without a name in her settings has none here either.
  await one("models", { real: serves([], [{ ...items[0]!, id: "models", name: "models" }]) });
  expect(main().querySelector(".cp-give p")!.textContent).toBe("Make a key in your own account at the provider, and paste it here.");
});

test("where Nora takes nothing from here the list says so, and leads nobody to a page for it", async () => {
  const maps: Outside = { ...plain, id: "google_maps", kind: "maps", name: "Google Maps", asks: ["key"], state: "not_set_up" }, lacks = "Her settings use it, but she has no key for it. So she gets no answer there.";
  const items = (offers: Outside["offers"]): Outside[] => [{ ...maps, offers }, { ...plain, ...HELD, id: "discord", name: "Discord", state: "needs_you" }];
  await open("connections", { real: serves([], items([])) });
  expect(stands()).toEqual({ "Google Maps": ["Needs you", `${lacks} The key is given on her own machine.`], Discord: ["Needs you", "The service no longer lets her in, so nobody there can reach her. It is connected again on her own machine."] });
  expect(main().querySelector(".cp-do .cp-go")).toBeNull();
  await gone();
  await open("connections", { real: serves([], items(["connect"])) });
  expect(stands()["Google Maps"]).toEqual(["Needs you", `${lacks} Give a key`]);
  await gone();
  await open("overview", { real: serves([], items([])) });
  expect([...main().querySelectorAll(".cp-needs .small")].map((s) => s.textContent)).toContain(`${lacks} The key is given on her own machine.`);
});

test("of one that is not set up nothing stands beside it, not even what a last message would be", async () => {
  await one("telegram", { real: serves([], [{ ...plain, id: "telegram", name: "Telegram", asks: ["token"], state: "not_set_up", used: false }]) });
  expect([main().querySelector("aside"), main().textContent!.includes("It is done on her own machine.")]).toEqual([null, true]);
});

test("a phone that is linked at her own machine is linked again here where there is a route for it, and is said to be done there where not", async () => {
  const HOST = "It is done on her own machine.", FILE = "in the file on Nora's own machine", says = () => [HOST, FILE].filter((x) => main().textContent!.includes(x));
  await one("whatsapp", { real: serves(), until: ".again" });
  expect([controls().map((c) => c.textContent), says()]).toEqual([["Connect again"], []]);
  await gone();
  await one("signal", { real: serves() });
  expect([controls(), says()]).toEqual([[], [HOST]]);
  await gone();
  await one("discord", { real: serves() });
  expect([controls(), says()]).toEqual([[], [FILE]]);
});

test("a key is given to Nora herself by the operation of the contract, and followed by its id until it works", async () => {
  const asked: string[] = [];
  await one("exa", { real: (url) => { asked.push(url.pathname); return null; } });
  const { api } = await import("../api/client"), post = vi.spyOn(api, "POST");
  await proven();
  await give("a-key-123");
  await sees(() => expect(said()).toMatch(/^It wasn't turned away|^It works|^Exa/));
  const body = post.mock.calls.find(([path]) => String(path) === "/v1/management/operations")![1] as { body: { id: string } };
  expect(body.body).toEqual({ id: expect.any(String), kind: "give_credential", subject: "exa", values: { key: "a-key-123" }, revision: expect.any(String) });
  expect(asked.filter((path) => path === `/v1/management/operations/${body.body.id}`).length).toBeGreaterThan(0);
});

test("whoever does not manage her accounts and keys is told so and not asked for: how each stands is all there is", async () => {
  const asked: string[] = [], less = (all: Place[]) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_grants"] as never } : x)), OTHERS = "is told only to whoever manages her accounts and keys.";
  await open("connections", { real: serves(asked), places: less });
  expect([rows().length, [...main().querySelectorAll("thead th")].map((th) => th.textContent), main().textContent!.includes(OTHERS), asked]).toEqual([6, ["Service", "State", "Since", "Last message"], true, []]);
  await gone();
  await one("telegram", { real: serves(asked), places: less });
  expect([controls(), main().textContent!.includes(OTHERS), main().textContent!.includes("own machine"), asked]).toEqual([[], true, false, []]);
});

test("what is too short to be a key is not sent, for Nora takes none below eight characters", async () => {
  await one("exa", { real: serves() });
  const { api } = await import("../api/client"), post = vi.spyOn(api, "POST");
  await give("seven77");
  expect([main().querySelector(".cp-give [role=alert]")!.textContent, post.mock.calls.length]).toEqual(["A key is one word of at least 8 characters, without a space. Paste all of it.", 0]);
});

/* a Nora that serves no connections yet links WhatsApp again by the route it has */

const real = (url: URL) => (url.pathname === "/v1/management/connections" ? new Response(JSON.stringify({ error: "not_found" }), { status: 404 }) : null);
const linkSays = () => box.querySelector(".again [role=status]")?.textContent;
/** Presses *Connect again* as somebody who proved who they are, and has the page look for the `looks`th time. */
async function linking(ends = "linked", looks = 1) {
  await one("whatsapp", { real, until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends } });
  await press(button(box, "Connect again"));
  await sees(() => expect(linkSays()).toBe("Asking WhatsApp for a code."));
  sampleState.relink!.looks = looks;
  return sampleState;
}

test("without a route for the connections WhatsApp is linked again with a code that is drawn on its page, and nothing else is offered there", async () => {
  const state = await linking();
  expect(controls().map((c) => c.textContent)).toEqual(["Stop"]);
  await sees(() => expect(box.querySelector(".again .qr")?.getAttribute("aria-label")).toBe("Code to scan with WhatsApp"));
  expect([box.querySelector(".again .qr")!.getAttribute("viewBox"), linkSays()]).toEqual(["0 0 65 65", expect.stringContaining("tap Link a device and scan this")]);
  state.relink!.looks = 12;
  await sees(() => expect(main().querySelector(".cp-top .st")!.textContent).toBe("Works"));
});

test("a phone with another number is told apart, and another try is a new request", async () => {
  const state = await linking("other_number", 12);
  await sees(() => expect(linkSays()).toContain("another number than the one Nora had"));
  const first = state.relink!.id;
  expect(box.querySelector(".again .qr")).toBeNull();
  await press(button(box, "Try again"));
  await sees(() => expect(linkSays()).toBe("Asking WhatsApp for a code."));
  expect(state.relink!.id).not.toBe(first);
});

test("a code is not shown any more once it was stopped or Nora does not answer", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")).not.toBeNull());
  const { api } = await import("../api/client");
  const away = vi.spyOn(api, "GET").mockRejectedValue(new TypeError("no line"));
  await sees(() => expect(linkSays()).toBe("Nora can't be reached just now. Trying again."));
  expect(box.querySelector(".again .qr")).toBeNull();
  away.mockRestore();
  await press(button(box, "Stop"));
  const { looks } = state.relink!;
  await act(async () => { await new Promise((told) => setTimeout(told, 2_200)); });
  expect([linkSays(), state.relink!.looks, !!button(box, "Connect again")]).toEqual([undefined, looks, true]);
});

test("a code stays to its end though she is let in meanwhile, and how WhatsApp stands is asked again after it", async () => {
  let linked = false;
  const asked: string[] = [], items = () => SERVED.map((x) => (x.id === "whatsapp" && linked ? { ...x, state: "connected" as const, offers: [] } : x));
  const { client } = await one("whatsapp", { real: (url) => serves(asked, items())(url), until: ".again" }), { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends: "linked" } });
  await press(button(box, "Connect again"));
  await sees(() => expect(box.querySelector(".again .qr")).not.toBeNull());
  linked = true;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "panel", "connections"] }); });
  await sees(() => expect(main().querySelector(".cp-top .st")!.textContent).toBe("Works"));
  expect([!!box.querySelector(".again .qr"), !!button(box, "Stop")]).toEqual([true, true]);
  const before = asked.length;
  sampleState.relink!.looks = 12;
  await sees(() => expect([box.querySelector(".again"), asked.length > before]).toEqual([null, true]));
});

test("a fresh WhatsApp is connected by whoever may choose her first account there, and then stands as one that is being tried", async () => {
  let linked = false;
  const fresh: Outside = { ...plain, id: "whatsapp", name: "WhatsApp", way: "scan", state: "not_set_up", offers: ["relink"] };
  const items = () => [linked ? { ...fresh, ...HELD, account: "… 5530", state: "connecting" as const, offers: [] } : fresh], real = (url: URL) => serves([], items())(url);
  await open("connections", { real });
  expect(main().querySelector("tbody")!.textContent).toContain("Connect");
  await gone();
  await one("whatsapp", { real, until: ".again" });
  const { sampleState } = await import("../api/sample/state"), says = main().querySelector(".cp-give")!.textContent;
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends: "linked" } });
  expect([says, !!button(box, "Connect again")]).toEqual([expect.stringMatching(/^Connect WhatsApp.*Choose this account with care/), false]);
  await press(button(box, "Show the code"));
  await sees(() => expect(box.querySelector(".again .qr")).not.toBeNull());
  linked = true;
  sampleState.relink!.looks = 12;
  await sees(() => expect([main().querySelector(".cp-top .st")!.textContent, box.querySelector(".again"), main().querySelector(".cp-give")]).toEqual(["Not checked, connecting", null, null]));
});

test("linking WhatsApp again asks who it is first, and nothing is asked of WhatsApp when that is left", async () => {
  await one("whatsapp", { real, until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: false, relink: null });
  await press(button(box, "Connect again"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(sampleState.relink).toBeNull();
});

test("the provider of models without a name of its own is called by what it is wherever a service is named", async () => {
  const items = SERVED.map((x) => (x.id === "models.openrouter" ? { ...x, id: "models", name: "models", state: "needs_you" as const } : x)), called = (within: string) => [...main().querySelectorAll(within)].map((x) => x.textContent);
  await open("connections", { real: serves([], items) });
  expect(bodies()["What she works with"]).toContain("Model provider");
  await gone();
  await open("connections", { item: "models", real: serves([], items) });
  expect(called("h1")).toEqual(["Model provider"]);
  await gone();
  await open("overview", { real: serves([], items) });
  expect([called(".cp-needs b").join(), called(".cp-list .cp-who")]).toEqual([expect.stringContaining("Model provider"), expect.arrayContaining(["Model provider"])]);
});

test("one that is being tried, or that waits, is to be finished, in the words of Health", async () => {
  const tried: Outside = { ...plain, id: "telegram", name: "Telegram", asks: ["token"], state: "needs_you", being_tried: true };
  await open("connections", { real: serves([], [tried]) });
  expect(way("Telegram").querySelector(".cp-go")!.textContent).toBe("Finish connecting");
});

test("without a route for the connections the page says of a phone what it offers to do about it", async () => {
  await one("whatsapp", { real, until: ".again" });
  const said = main().querySelector(".note.bad")!.textContent!;
  expect([said.endsWith("Connect it again to have it back."), said.includes("on her own machine"), !!button(main(), "Connect again")]).toEqual([true, false, true]);
});

test("one that has been out for days says since when", async () => {
  await having("whatsapp", { since: new Date(Date.now() - 2 * 86_400_000).toISOString() });
  await one("whatsapp");
  expect(main().querySelector(".note.bad")!.textContent).toMatch(/^WhatsApp has not let her in since [A-Z][a-z]{2} \d\d:\d\d\. /);
});

test.each([false, true])("a state of a connection that this version doesn't know leaves the page standing (on a phone: %s)", async (phone) => {
  const real_ = serves([], [{ ...plain, id: "signal", kind: "chat", name: "Signal", state: "somewhere" as never, offers: ["pause"] }]);
  await open("connections", { real: real_, phone });
  expect(main().textContent).toContain("Signal");
  await gone();
  await one("signal", { real: real_, phone });
  expect(main().querySelector(".cp-top")!.textContent).toContain("Signal");
});

test.each([false, true])("a kind of connection that this version doesn't know is told as that, and the page stands (on a phone: %s)", async (phone) => {
  const real_ = serves([], [{ ...plain, id: "calendar", kind: "calendar" as never, name: "Calendar", state: "connected", offers: ["pause", "disconnect"] }]);
  await open("connections", { real: real_, phone });
  expect(main().textContent).toMatch(/Calendar ?Something this version has no name for/);
  await gone();
  await one("calendar", { real: real_, phone });
  expect(main().querySelector(".cp-top")!.textContent).toContain("Something this version has no name for");
});


test("every connection has a short address of its own, whatever a provider of models is called", () => {
  const ids = ["telegram", "exa", "google_maps", "models", "models.openrouter", "models.anthropic", "models.exa", "models.google-maps", "models.models", "models.OpenRouter", "models.openrouter ", "models.my_proxy", "models.my-proxy", "models.a.b", "models.中", "models.漢"];
  const addresses = ids.map(addressOfWay);
  expect(addresses.filter((a) => !/^\/panel\/connections\/[a-z0-9._~-]+$/.test(a))).toEqual([]);
  expect(new Set(addresses).size).toBe(ids.length);
  expect(["google_maps", "models.openrouter", "models.anthropic"].map(addressOfWay)).toEqual(["/panel/connections/google-maps", "/panel/connections/openrouter", "/panel/connections/anthropic"]);
});

test("a name that isn't plain in an address is told there as a model's price is", () => {
  expect(addressOfWay("models.Open Router")).toBe(`/panel/connections/${priceName("Open Router")}`);
  expect(addressOfWay("models.Open Router")).toMatch(/\/open-router~[0-9a-f]{8}$/);
});

test("a provider of models that is called as a service is has the sum behind its name, and each of the two opens its own page", async () => {
  const items: Outside[] = [{ ...plain, id: "exa", kind: "search", name: "Exa", state: "connected", offers: ["pause"] }, { ...plain, id: "models.exa", kind: "models", name: "exa", state: "connected", offers: ["pause"] }];
  await open("connections", { real: serves([], items) });
  const links = rows().map((row) => row.querySelector("th a")!.getAttribute("href")!).sort();
  expect(links).toEqual(["/panel/connections/exa", expect.stringMatching(/^\/panel\/connections\/exa~[0-9a-f]{8}$/)]);
  for (const [link, purpose] of [[links[0]!, "Web search"], [links[1]!, "Models"]]) {
    await gone();
    await one(link!.split("/").at(-1)!, { real: serves([], items) });
    expect(main().querySelector(".cp-top")!.textContent).toContain(purpose);
  }
});
