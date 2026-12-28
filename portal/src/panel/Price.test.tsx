import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Rates } from "../api/panel";
import { answering, button, figureOf, gone, main, open, press, proven, sees, type } from "./inTest";

const table = (name: string) => [...main().querySelectorAll(`table[aria-label="${name}"] tbody tr`)].map((r) => [...r.children].map((c) => c.textContent));
const named = (way: Element) => way.querySelector(":scope > span:last-child")!.firstChild!.textContent;
const ways = () => [...main().querySelectorAll(".cp-way-of")];
const radio = (name: string) => ways().find((way) => named(way) === name)!.querySelector("[role=radio]")!;
const chosen = () => ways().filter((way) => way.querySelector("[aria-checked=true]")).map(named);
const field = (name: string) => { const label = [...main().querySelectorAll(".cp-rates label")].find((l) => l.textContent === name)!; return document.getElementById(label.getAttribute("for")!) as HTMLInputElement; };
const says = () => main().querySelector(".cp-ask [role=status]")?.textContent;
const save = (name = "Save") => press(button(main(), name));
const saved = () => sees(() => expect(main().querySelector(".cp-saved")!.textContent).toBe("Saved"));
const sample = () => import("../api/sample/prices");
const held = async (model: string) => (await sample()).prices().items.find((p) => p.id === model)!;
const usd = (input: string, cached: string, output: string): Rates => ({ currency: "USD", input, cached, output });
const costs = () => figureOf("Cost") ?? figureOf("Cost at list price");

test("each model stands with what it costs, the one without a price first, and leads to its own page", async () => {
  await open("usage");
  await sees(() => expect(table("What each model costs")).toEqual([
    ["looker-1", "", "", "", "Not priced"], ["hearer-2", "US$0.20", "US$0.20", "US$0.20", "List price"], ["talker-large", "US$1.10", "US$0.11", "US$4.40", "List price"], ["thinker-small", "US$0.30", "US$0.03", "US$1.20", "List price"],
  ]));
  expect(main().querySelector("a[href='/panel/usage/looker-1']")).not.toBeNull();
  expect((await import("./Price")).addressOfPrice("maker/model")).toBe("/panel/usage/maker%2Fmodel");
  // A small part of a cent is no nothing.
  expect((await import("./parts")).rate("0.0025", "USD")).toBe("US$0.0025");
});

test("a flat plan costs nothing from now on, is a price all the same, and what is on record keeps the one it had", async () => {
  await proven();
  await open("usage", { item: "talker-large" });
  expect([chosen(), says()]).toEqual([["The maker's list price"], undefined]);
  await press(radio("Nothing, for a flat plan"));
  expect(says()).toBe("From now on its calls cost nothing.");
  await save();
  await saved();
  const now = await held("talker-large");
  expect([now.price, now.list_price, now.own.map((x) => typeof x.since)]).toEqual([usd("0", "0", "0"), false, ["string"]]);
  expect([chosen(), table("What it costs")]).toEqual([["Nothing, for a flat plan", "Those from now on"], [["Flat plan", "US$0.00", "US$0.00", "US$0.00"], ["List price", "US$1.10", "US$0.11", "US$4.40"]]]);
});

test("that it is saved is said once the page has read it, so that what was there before does not come back", async () => {
  await proven();
  const { panel } = await import("../api/panel"), prices = panel.prices as unknown as { queryFn: () => Promise<unknown> }, read = prices.queryFn;
  prices.queryFn = async () => { await new Promise((go) => setTimeout(go, 500)); return read(); };
  await open("usage", { item: "talker-large" });
  await press(radio("Nothing, for a flat plan"));
  await save();
  const seen = new Set<string>();
  await sees(() => { seen.add(chosen()[0]!); expect(main().querySelector(".cp-saved")!.textContent).toBe("Saved"); });
  expect([...seen, chosen()[0]]).toEqual(["Nothing, for a flat plan", "Nothing, for a flat plan"]);
});

test("a price of its own is typed as it is written, counts for all that is on record where that is meant, and the sum is at list price no more", async () => {
  await proven();
  await open("usage");
  const before = costs().querySelector("h2")!.textContent;
  await gone();
  await open("usage", { item: "looker-1" });
  await press(radio("A price of its own"));
  await type(field("Tokens in"), "0,25");
  await type(field("Tokens out"), " 1.5 ");
  await press(radio("Every call on record"));
  expect(says()).toBe("For all of its calls, past ones as well, a million tokens cost US$0.25 in, US$0.25 from the cache and US$1.50 out.");
  await save();
  await saved();
  const now = await held("looker-1");
  // Decimal numbers stay the text that they are, and without one of its own the cache costs what other input does.
  expect([now.price, now.own.map((x) => x.since)]).toEqual([usd("0.25", "0.25", "1.5"), [null]]);
  await gone();
  await open("usage");
  expect([before, costs().querySelector("h2")!.textContent, JSON.stringify(table("Usage")).includes("Not priced")]).toEqual(["Cost at list price", "Cost", false]);
});

test("back to the list price takes back all that was set, for past calls too, and only where there is one", async () => {
  await proven();
  const { changePrice } = await sample();
  changePrice({ kind: "set_price", subject: "talker-large", price: usd("0", "0", "0"), applies: "every_call", revision: (await held("talker-large")).revision });
  await open("usage", { item: "talker-large" });
  await press(radio("The maker's list price"));
  expect(says()).toContain("past ones as well. What was set here is gone.");
  await save();
  await saved();
  expect([(await held("talker-large")).list_price, main().querySelector("aside")]).toEqual([true, null]);
  await gone();
  await open("activity", { item: `change-${(await import("../api/sample/record")).changesMade()[0]!.id}` });
  expect(main().querySelector("h1")!.textContent).toBe("Back to the list price: talker-large");
  await gone();
  await open("usage", { item: "looker-1" });
  expect([radio("The maker's list price").getAttribute("aria-disabled"), chosen()]).toEqual(["true", []]);
});

test("what is no number and what is no currency is said at its field, and nothing is asked of Nora", async () => {
  await proven();
  await open("usage", { item: "looker-1" });
  const { revision } = await held("looker-1");
  await press(radio("A price of its own"));
  await type(field("Currency"), "D");
  await type(field("Tokens in"), "-1");
  await save();
  const alerts = () => [...main().querySelectorAll(".cp-rates [role=alert]")].map((a) => a.textContent);
  expect([alerts(), document.activeElement === field("Currency"), (await held("looker-1")).revision]).toEqual([["Three letters, such as USD.", "This has to be a number, such as 0.25.", "This has to be a number, such as 0.25."], true, revision]);
});

test("where somebody else has set it meanwhile, that is said first, and only then is it set anew", async () => {
  await proven();
  await open("usage", { item: "looker-1" });
  await press(radio("Nothing, for a flat plan"));
  (await sample()).changePrice({ kind: "set_price", subject: "looker-1", price: usd("9", "8", "7"), applies: "every_call", revision: (await held("looker-1")).revision });
  await save();
  await sees(() => expect(says()).toContain("Somebody else has set it to US$9.00 · US$8.00 · US$7.00 meanwhile."));
  expect([(await held("looker-1")).price, main().querySelector(".cp-ask .danger")]).toEqual([usd("9", "8", "7"), null]);
  await save("Save mine all the same");
  await saved();
  expect((await held("looker-1")).price).toEqual(usd("0", "0", "0"));
});

test("chosen back to what holds there is nothing to save, and Leave it takes it all back", async () => {
  await open("usage", { item: "talker-large" });
  await press(radio("A price of its own"));
  expect(says()).toBeDefined();
  await press(radio("The maker's list price"));
  expect(says()).toBeUndefined();
  await press(radio("Nothing, for a flat plan"));
  await press(button(main(), "Leave it as it is"));
  expect([says(), chosen(), document.activeElement]).toEqual([undefined, ["The maker's list price"], radio("The maker's list price")]);
});

test("prices that can't be read are said to be that, and no change of any is offered", async () => {
  const real = (url: URL) => (url.pathname === "/v1/management/prices" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null);
  await open("usage", { real });
  expect([table("What each model costs"), main().textContent]).toEqual([[], expect.stringContaining("What the models cost can't be read right now")]);
  await gone();
  await open("usage", { item: "talker-large", real });
  expect([main().querySelector("form"), main().textContent]).toEqual([null, expect.stringContaining("What the models cost can't be read right now")]);
});

/** What was sent of prices, with the first of them answered so. */
async function first(answer: "lost" | "undone") {
  const { api } = await import("../api/client"), sends = api.POST as never as (path: string, init: object) => unknown, sent: { id: string; applies: string }[] = [];
  vi.spyOn(api, "POST").mockImplementation(((path: string, init: { body: { id: string; applies: string } }) => {
    if (path !== "/v1/management/operations") return sends(path, init);
    sent.push(init.body);
    if (sent.length > 1) return sends(path, init);
    return answer === "lost" ? Promise.reject(new TypeError("no line")) : Promise.resolve({ error: { outcome: "unavailable", payload: { id: init.body.id, outcome: "unavailable" } }, response: new Response(null, { status: 503 }) });
  }) as never);
  return sent;
}
test.each([["lost", true], ["undone", false]] as const)("a price asked for again after an answer that was %s is the very same one: %s", async (answer, same) => {
  await open("usage", { item: "talker-large" });
  await proven();
  const sent = await first(answer);
  await press(radio("Nothing, for a flat plan"));
  await save();
  await sees(() => expect(main().querySelector(".cp-ask [role=alert]")).not.toBeNull());
  await new Promise((go) => setTimeout(go, 20));
  await save();
  await saved();
  expect([sent.length, sent[0]!.id === sent[1]!.id, sent.map((x) => x.applies)]).toEqual([2, same, ["from_now", "from_now"]]);
});

test("while a price is on its way its fields are held, and where somebody else set the very same there is nothing left to save", async () => {
  await proven();
  await open("usage", { item: "looker-1" });
  await press(radio("Nothing, for a flat plan"));
  (await import("../api/demo")).demo.next.set("slow");
  await save();
  await vi.waitFor(() => expect(main().querySelector(".cp-noted")).not.toBeNull(), { timeout: 4_000, interval: 10 });
  expect(main().querySelector("[role=radiogroup]")!.getAttribute("aria-readonly")).toBe("true");
  await saved();
  await press(radio("Every call on record"));
  await act(async () => { (await sample()).changePrice({ kind: "set_price", subject: "looker-1", price: usd("0", "0", "0"), applies: "every_call", revision: (await held("looker-1")).revision }); (await import("../api/sample/state")).announce("manage"); });
  await sees(() => expect([says(), chosen()]).toEqual([undefined, ["Nothing, for a flat plan", "Every call on record"]]));
});

/** What was set for a model as the command at the host can set it, with one that counts only later. */
async function setAtHost() {
  const { nowMs } = await import("../now"), day = 86_400_000, on = (days: number) => new Date(nowMs() + days * day).toISOString();
  await answering(({ prices }) => ({ prices: () => ({ complete: true, items: prices().items.map((x) => (x.id !== "talker-large" ? x : {
    ...x, price: usd("2", "1", "3"), list_price: false, set_as: "talker-large-1209",
    own: [{ price: usd("9", "9", "9"), since: on(30), set_at: null, set_by: null }, { price: usd("2", "1", "3"), since: on(-3), set_at: on(-3), set_by: { id: "person-theo", name: "Theo" } }, { price: usd("0", "0", "0"), since: null, set_at: null, set_by: null }],
  })) }) }));
}
test("all that was set stands beside it with from when it counts, and what counts only later is never said to hold", async () => {
  await setAtHost();
  await open("usage", { item: "talker-large" });
  expect(table("What it costs")[0]).toEqual(["Own price", "US$2.00", "US$1.00", "US$3.00"]);
  const all = [...main().querySelectorAll("aside li")].map((li) => [...li.children].map((x) => x.textContent));
  expect(all).toEqual([
    ["US$9.00 · US$9.00 · US$9.00", expect.stringMatching(/^It counts for calls from .+ on\.$/)], ["US$2.00 · US$1.00 · US$3.00", expect.stringMatching(/^It counts for calls since /), expect.stringMatching(/^Set .+ by Theo$/)], ["Flat plan", "It counts for every call on record."],
  ]);
  expect([chosen(), main().textContent!.includes("This model is known as talker-large-1209 too.")]).toEqual([["A price of its own", "Those from now on"], true]);
  // One that is set now takes the later one back, and that is said.
  await press(radio("Nothing, for a flat plan"));
  expect(says()).toBe("From now on its calls cost nothing. What was set for later is taken back.");
  await press(radio("Every call on record"));
  expect(says()).toBe("All of its calls cost nothing, past ones as well.");
});

test("a change of a price leads to its page by the name that it was set under", async () => {
  await setAtHost();
  await open("usage", { item: "talker-large-1209" });
  expect(main().querySelector("h1")!.textContent).toBe("talker-large");
});

test("a change of a price says from what to what, and for which calls", async () => {
  await proven();
  const { changePrice } = await sample(), { changesMade } = await import("../api/sample/record");
  changePrice({ kind: "set_price", subject: "talker-large", price: usd("2", "1", "3"), applies: "every_call", revision: (await held("talker-large")).revision });
  const { id } = changesMade()[0]!;
  await open("activity", { item: `change-${id}` });
  const facts = () => Object.fromEntries([...main().querySelectorAll("dl > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent]));
  await sees(() => expect(facts()).toMatchObject({ "From and to": "none set here to US$2.00 · US$1.00 · US$3.00", "For which calls": "It counts for every call on record." }));
});
