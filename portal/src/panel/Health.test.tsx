// One truth about how she is, on every page that tells it (docs/design/web/status.md#one-answer-everywhere): one count, one word and one reason, whoever looks and however wide the window is.
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { Offer, Standing } from "../api/panel";
import { answering, at, box, card, gone, main, open, press, sees, standing } from "./inTest";

/** Waits until her accounts were read. Her health is known by then from the mark in the menu, so the page is drawn before they are asked for, and that nothing is being read says not yet that they were. */
async function accounts(client: QueryClient) {
  await sees(() => { const read = client.getQueryState(["managed", "panel", "connections"]); expect([read?.fetchStatus, read?.status]).toEqual(["idle", "success"]); });
  await act(async () => { await new Promise((told) => setTimeout(told)); });
}

let root: Root | undefined, page: HTMLElement;
/** Health as everybody has it, outside of the control panel. */
async function everybody({ phone = false, manages = true, keys = true } = {}) {
  const [{ default: StatusPage }, { session }, { demo }, { standing: held }, { newCache }, { onPhone }] = await Promise.all([import("../status/StatusPage"), import("../shell/session"), import("../api/demo"), import("../api/sample/manage"), import("../api/cache"), import("../shell/phone")]);
  demo.manages.set(manages);
  if (!keys) { const all = held.places; held.places = () => all().map((x) => ({ ...x, actions: x.actions.filter((a) => a !== "manage_credentials") })); }
  onPhone.set(phone);
  at.search = {};
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = newCache();
  await leave();
  document.body.append((page = document.createElement("main")));
  root = createRoot(page);
  await act(async () => root!.render(<QueryClientProvider client={client}><StatusPage /></QueryClientProvider>));
  await sees(() => { expect(page.querySelector("[data-part]")).not.toBeNull(); expect(client.isFetching()).toBe(0); });
  if (manages && keys) await accounts(client);
  else await act(async () => { await new Promise((told) => setTimeout(told)); });
  return client;
}
const leave = async () => { if (root) await act(async () => root!.unmount()); root = undefined; page?.remove(); };
afterEach(leave);

const text = (el: Element | null | undefined) => el?.textContent ?? null, row = (within: Element, id: string) => within.querySelector(`[data-part="${id}"]`)!;
const listed = (name: string, of: string) => [...card(name).querySelectorAll("li")].find((li) => li.textContent!.includes(of));
/** How a row says that something stands, without for how long. */
const word = (el: Element | null | undefined) => (text(el?.querySelector(".st, .how")) ?? "").replace(/(, down)? for .*/, "");

describe("how many of her parts work", () => {
  /** What each page says of it, which on a desktop is one sentence among others. */
  const all = async () => {
    const said: (string | undefined)[] = [], count = (el: Element | null | undefined) => said.push(/\d+ of \d+ parts work/.exec(text(el) ?? "")?.[0]);
    for (const phone of [false, true]) {
      await open("overview", { phone });
      count(phone ? [...main().querySelectorAll(".cp-fold h2")].find((h) => h.textContent!.startsWith("Health")) : card("Health"));
      await open("health", { phone });
      count(main());
      await gone();
      await everybody({ phone });
      count(page);
      await leave();
    }
    return said;
  };
  test("is one number on Overview, in the panel's Health and on the page of everybody, on a desktop and on a phone", async () => {
    expect(await all()).toEqual(Array(6).fill("11 of 14 parts work"));
  });
  test("is one number also where a connection is slow, is being tried or lacks its key, which the connections tell of beside it", async () => {
    await standing({ life360: "connecting", "models.openrouter": "no_key" }, { parts: { positions: "unavailable", model: "unavailable", "platform.signal": ["degraded", "behind"] } });
    expect(await all()).toEqual(Array(6).fill("11 of 14 parts work"));
  });
  test("is of the parts that somebody is told of who looks after nothing, and one number for them as well", async () => {
    const said: unknown[] = [];
    for (const phone of [false, true]) { await everybody({ phone, manages: false }); said.push(/\d+ of \d+ parts work/.exec(text(page)!)?.[0], page.querySelectorAll("[data-part]").length); }
    expect(said).toEqual(["10 of 13 parts work", 13, "10 of 13 parts work", 13]);
  });
});

describe("one fault", () => {
  /** A state of a connection as the service pairs it with what is recorded of its part, and the word for both. */
  const PAIRS: [what: string, connection: Standing, part: string | [string, string], is: string][] = [
    ["it was signed out", "needs_you", ["unavailable", "signed_out"], "Needs you"],
    ["its key was turned away", "needs_you", ["unavailable", "refused"], "Needs you"],
    ["it doesn't answer", "not_working", ["unavailable", "not_answering"], "Down"],
    ["it is slow, which the connections don't say", "connected", ["degraded", "behind"], "Slow"],
    ["it is being tried and was down before", "connecting", ["unavailable", "signed_out"], "Not checked"],
    ["nobody can tell", "unknown", "unknown", "Not checked"],
    ["nothing is wrong", "connected", "ok", "Works"],
  ];
  test.each(PAIRS)("has one word on every page, where %s", async (_what, connection, part, is) => {
    await standing({ telegram: connection }, { parts: { "platform.telegram": part } });
    await open("overview");
    const words = [word(listed("Connections", "Telegram"))];
    // What works is among those of its group there.
    if (is !== "Works") words.push(word(listed("Health", "Telegram")));
    await open("connections");
    words.push(word([...main().querySelectorAll("tbody tr:not([data-group])")].find((li) => li.textContent!.includes("Telegram"))));
    for (const phone of [false, true]) { await accounts((await open("health", { phone })).client); words.push(word(row(main(), "platform.telegram"))); }
    await gone();
    for (const phone of [false, true]) { await everybody({ phone }); words.push(word(row(page, "platform.telegram"))); }
    expect(words.map((w) => w.split(", ")[0])).toEqual(Array(words.length).fill(is));
  });
  test("has the same word and reason on Overview once her connections can't be read, for her health tells of it too", async () => {
    await answering(() => ({ connections: () => { throw new TypeError("no line"); } }));
    await open("overview");
    expect([text(main().querySelector(".cp-needs b")), text(main().querySelector(".cp-needs .small")), word(listed("Health", "WhatsApp"))]).toEqual(["WhatsApp needs you.", "What is written on WhatsApp doesn't reach her, and she can't answer there. Its account was signed out, so whoever runs Nora has to connect it again.", "Needs you"]);
  });
  test.each([["signed_out", "Its account was signed out. Connect it again to have it back."], ["refused", "It no longer accepts her key. With a new one it works again."]])("has one reason on every page, which asks it of whoever has the way there: %s", async (reason, asks) => {
    await standing({ telegram: "needs_you" }, { parts: { "platform.telegram": ["unavailable", reason] } });
    const why = `What is written on Telegram doesn't reach her, and she can't answer there. ${asks}`;
    await open("overview");
    const said = [text(main().querySelector(".cp-needs .small"))];
    await open("connections");
    said.push(text(main().querySelector("tbody .cp-do"))!.replace(/ Connect again$/, ""));
    await open("connections", { item: "telegram" });
    // Its own page says first what happened and when, and then that reason.
    said.push(text(main().querySelector(".note.bad"))!.replace(/^Telegram (let her go today at|has not let her in since) [^.]+\. /, ""));
    await accounts((await open("health")).client);
    said.push(text(row(main(), "platform.telegram").querySelector(".says .small")), text(main().querySelector("header p")));
    await gone();
    await everybody({ phone: true });
    said.push(text(row(page, "platform.telegram").querySelector("[data-slot=item-description]"))!.replace(/^Needs you/, ""));
    await press(row(page, "platform.telegram").querySelector(".cp-over"));
    await sees(() => expect(document.querySelector(".cp-below .seam")).not.toBeNull());
    said.push(text(document.querySelectorAll(".cp-below p")[1]));
    expect(said).toEqual(Array(7).fill(why));
  });
});

test("what a newer Nora says that this page has no word for is not checked, everywhere, and breaks no page", async () => {
  await standing({ telegram: "resting", tavily: "resting" }, { parts: { "platform.telegram": ["resting", "signed_out"], files: "resting" } });
  await open("overview");
  expect([text(main().querySelector(".cp-how")), word(listed("Connections", "Telegram")), word(listed("Connections", "Tavily")), word(listed("Health", "Telegram")), word(listed("Health", "File storage")), main().querySelector(".cp-needs")]).toEqual([expect.stringMatching(/^Nora answers people\. .*can't be checked\./), ...Array(4).fill("Not checked"), null]);
  await open("connections");
  expect([...main().querySelectorAll("tbody tr:not([data-group])")].filter((li) => word(li) === "Not checked").map((li) => text(li.querySelector("a")))).toEqual(["Telegram", "Tavily"]);
  for (const phone of [false, true]) { await everybody({ phone }); expect(["platform.telegram", "files"].map((id) => word(row(page, id)))).toEqual(["Not checked", "Not checked"]); }
});

test("it has one name in its address, in both menus, in the search and over the page, in every language", async () => {
  const [{ p }, { t, learn, language }] = await Promise.all([import("./words"), import("../i18n")]);
  for (const [of, name] of [["en", "Health"], ["zh-Hant-HK", "運作狀況"], ["zh-Hans", "运行状况"]] as const) {
    await learn(of);
    language.set(of);
    // The menu, the search and the browser's tab have the first, the panel's menu and pages the second.
    expect([t("nav.health"), p("page.health")]).toEqual([name, name]);
    await everybody();
    expect(text(page.querySelector("h1"))).toBe(name);
  }
});

test("whatever stands on a page stands in one of six ways, and each has its word in every language", async () => {
  const [{ saysOf }, { word: said, MARKS }, { language }] = await Promise.all([import("./parts"), import("../status/stands"), import("../i18n")]);
  const EVERY = { connected: 1, needs_you: 1, waiting: 1, not_working: 1, partly: 1, no_key: 1, paused: 1, not_set_up: 1, unused: 1, connecting: 1, unknown: 1, unwatched: 1, yet: 1 } satisfies Record<Standing, 1>;
  for (const [of, WORDS] of [["en", ["Works", "Slow", "Needs you", "Down", "Off", "Not checked"]], ["zh-Hant-HK", ["正常", "緩慢", "需要你處理", "停了", "關閉", "未檢查"]], ["zh-Hans", ["正常", "缓慢", "需要你处理", "停了", "关闭", "未检查"]]] as const) {
    language.set(of);
    expect((Object.keys(MARKS) as (keyof typeof MARKS)[]).map(said)).toEqual(WORDS);
    const first = Object.keys(EVERY).map((state) => saysOf({ state, health_part: null } as never).split(/, |，/)[0]);
    expect(first.filter((w) => !(WORDS as readonly string[]).includes(w!))).toEqual([]);
    // One that this page does not know yet has the last of them.
    expect(saysOf({ state: "resting", health_part: null } as never)).toBe(WORDS[5]);
  }
  // Red is only what somebody has to look at.
  expect(Object.entries(MARKS).filter(([, [mood]]) => mood === "bad").map(([stand]) => stand)).toEqual(["needs_you", "down"]);
});

describe("what only somebody can mend", () => {
  /** Of an account that was signed out, and of a key that was turned away. */
  const YOURS = { en: ["Its account was signed out. Connect it again to have it back.", "It no longer accepts her key. With a new one it works again."], "zh-Hant-HK": ["它的帳戶被登出了，重新連接後就能恢復。", "它不再接受她的密鑰，換上新的就能恢復。"], "zh-Hans": ["它的账号被登出了，重新连接后就能恢复。", "它不再接受她的密钥，换上新的就能恢复。"] } as const;
  const THEIRS = { en: ["Its account was signed out, so whoever runs Nora has to connect it again.", "It no longer accepts her key, so whoever runs Nora has to renew it."], "zh-Hant-HK": ["它的帳戶被登出了，需要由管理 Nora 的人重新連接。", "它不再接受她的密鑰，需要由管理 Nora 的人更新。"], "zh-Hans": ["它的账号被登出了，需要由管理 Nora 的人重新连接。", "它不再接受她的密钥，需要由管理 Nora 的人更新。"] } as const;
  const ways = (within: Element) => [...within.querySelectorAll('a[href^="/panel/connections/"]')].map((a) => [a.textContent, a.getAttribute("href")]);
  test("has the way to where it is done beside it, for whoever looks after her accounts, on a desktop and on a phone", async () => {
    const again = ["Connect again", "/panel/connections/whatsapp"];
    await everybody();
    // Beside the sentence that names it, and in its row.
    expect(ways(page)).toEqual([again, again]);
    await everybody({ phone: true });
    expect([ways(page), ways(row(page, "platform.whatsapp"))]).toEqual([[again], [again]]);
    await accounts((await open("health")).client);
    expect(ways(main())).toEqual([again, again]);
  });
  test("is there for a phone that Nora offers to link again, on every page, and for none that she does not offer it of", async () => {
    // As she serves it today: the host holds the phone, and to link it again is all that she offers.
    const serving = async (offers: Offer[]) => { vi.resetModules(); await answering(({ connections }) => ({ connections: () => { const all = connections(); return { ...all, items: all.items.map((c) => (c.id === "whatsapp" ? { ...c, at_host: true, offers } : c)) }; } })); };
    const everywhere = async () => {
      const said: number[] = [];
      for (const phone of [false, true]) { await everybody({ phone }); said.push(ways(row(page, "platform.whatsapp")).length); await leave(); }
      await accounts((await open("health")).client);
      said.push(ways(row(main(), "platform.whatsapp")).length);
      for (const phone of [false, true]) for (const list of ["overview", "connections"] as const) { await open(list, { phone }); said.push(Number(text(main())!.includes("Connect it again to have it back."))); }
      await open("connections", { item: "whatsapp" });
      said.push(main().querySelectorAll(".again button").length);
      await gone();
      return said;
    };
    await serving(["relink"]);
    expect(await everywhere()).toEqual(Array(8).fill(1));
    await serving([]);
    expect(await everywhere()).toEqual(Array(8).fill(0));
  });
  test("is offered to nobody who could not do it", async () => {
    const client = await everybody({ keys: false }), asked = client.getQueryCache().getAll().filter((x) => x.queryKey.includes("connections") && x.state.status !== "pending");
    // Her accounts are not asked for either, which Nora would refuse them.
    expect([ways(page), text(page.querySelector("h2")), asked]).toEqual([[], "WhatsApp needs you.", []]);
    await everybody({ manages: false });
    // They are not told why, so it is down, and nothing is asked of them.
    expect([ways(page), text(page.querySelector("h2")), word(row(page, "platform.whatsapp"))]).toEqual([[], "WhatsApp is down.", "Down"]);
  });
  test.each([["a key that was turned away", "needs_you", "Give a new key"], ["a key that is missing", "no_key", "Give a key"], ["a key that somebody paused", "paused", "Go on with the key"]])("is called what is done there: %s", async (_what, state, does) => {
    await standing({ "models.openrouter": state }, { parts: { model: state === "needs_you" ? ["unavailable", "refused"] : "unavailable" } });
    await everybody();
    expect([word(row(page, "model")), ways(row(page, "model"))]).toEqual(["Needs you", [[does, "/panel/connections/openrouter"]]]);
  });
  test("has no way where it is done on her own machine, and is asked of whoever runs Nora", async () => {
    await standing({ instagram: "needs_you" }, { parts: { "platform.instagram": ["unavailable", "signed_out"] } });
    await everybody();
    expect([word(row(page, "platform.instagram")), ways(page), text(row(page, "platform.instagram").querySelector(".says .small"))]).toEqual(["Needs you", [], expect.stringContaining(THEIRS.en[0])]);
    await open("connections");
    const why = text([...main().querySelectorAll("tbody tr:not([data-group])")].find((li) => li.textContent!.includes("Instagram"))!.querySelector(".cp-do"));
    expect(why).toMatch(/so whoever runs Nora has to connect it again\. It is connected again on her own machine\.$/);
  });
  test("is asked of whoever has the way to it beside it, and of whoever runs Nora by everybody else, in every language", async () => {
    const [{ learn, language }, { meaning }] = await Promise.all([import("../i18n"), import("../status/why")]);
    for (const keys of [true, false]) for (const of of ["en", "zh-Hant-HK", "zh-Hans"] as const) for (const phone of [false, true]) {
      await learn(of);
      language.set(of);
      await everybody({ phone, keys });
      const whatsapp = row(page, "platform.whatsapp"), says = text(whatsapp)!;
      expect([of, phone, ways(whatsapp).length > 0, says.includes(YOURS[of][0]), says.includes(THEIRS[of][0])]).toEqual([of, phone, keys, keys, !keys]);
      expect(meaning({ id: "positions", state: "unavailable", reason: "refused" }, keys)).toContain((keys ? YOURS : THEIRS)[of][1]);
    }
  });
});

describe("the page of everybody on a phone", () => {
  const names = () => [...page.querySelectorAll("[data-part] [data-slot=item-title]")].map((n) => n.textContent);
  test("says first what does not work and why, as the panel does, and how each stands below its name, where nothing lies over it", async () => {
    await everybody({ phone: true });
    expect([text(page.querySelector("h1")), text(page.querySelector(".cp-how")), page.querySelector(".weft"), names().slice(0, 4)]).toEqual(["Health", "WhatsApp needs you.", null, ["WhatsApp", "File storage", "Her computer", "Discord"]]);
    expect([page.querySelectorAll(".cp-worth").length, page.querySelectorAll(".cp-wants .st").length]).toEqual([0, 14]);
    await open("health", { phone: true });
    // There a bar at the foot keeps the edge free, and what works says so at the right.
    expect(main().querySelectorAll(".cp-worth .st").length).toBe(11);
  });
  test("opens the days before for whoever looks after something, and has nothing to open for anybody else", async () => {
    await everybody({ phone: true });
    await press(row(page, "files").querySelector(".cp-over"));
    await sees(() => expect([at.search.over, text(document.querySelector(".cp-below h2")), !!document.querySelector(".cp-below .seam")]).toEqual(["files", "File storage", true]));
    await everybody({ phone: true, manages: false });
    at.set({ over: "files" });
    expect([page.querySelectorAll("button").length, document.querySelector(".cp-below"), names().includes("Online activity")]).toEqual([0, null, false]);
  });
});

test("why a figure is not whole stands behind one word, and one that is whole has no such word", async () => {
  await open("overview", { until: ".cp-figures .cp-change" });
  const lines = (name: string) => { const figure = [...main().querySelectorAll(".cp-figures > section")].find((s) => s.querySelector("h3")!.textContent === name)!; return { why: figure.querySelector("details"), lines: figure.querySelectorAll(":scope > p.small.soft").length }; };
  const cost = lines("Cost at list price");
  expect([cost.why!.open, text(cost.why!.querySelector("summary")), text(cost.why!.querySelector("p")), cost.lines]).toEqual([false, "Incomplete", expect.stringMatching(/tokens.*Some of it is missing: calls without a price/), 0]);
  expect([lines("Time to answer"), lines("Messages answered")]).toEqual([{ why: null, lines: 1 }, { why: null, lines: 0 }]);
  expect(box.querySelectorAll(".cp-why").length).toBe(1);
});
