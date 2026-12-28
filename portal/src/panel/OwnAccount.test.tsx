// One's first chat account, in the build that asks Nora: what is said before anything counts, every way it can be refused, and going on with it elsewhere. She is stood in for by the rules of nora/people/app/first_account.py.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import { button as at, gone, main, open as page, press, sees, type } from "./inTest";

type Item = Schemas["ManagementOperationItem"];
type Op = { id: string; kind: string; subject?: string; code?: string; confirmed?: boolean };
const KEPT = "nora/first-account", CODE = "7K2M-9QXD-4TBH", MINUTE = 60_000, DAY = 1_440 * MINUTE;
const account = (platform: string, name: string | null, digits: string | null) => ({ platform, name, digits });
const CODES: Record<string, [Schemas["ClaimedAccountItem"], string?]> = {
  [CODE]: [account("signal", "Ines", "4127")], NAME: [account("telegram", "ends in 4127", null)], BARE: [account("signal", null, null)],
  OTHER: [account("discord", "mei", null)],
  TAKEN: [account("whatsapp", "Ines", "0932"), "account_taken"], SHUT: [account("signal", "Ines", "4127"), "account_restricted"], TWICE: [account("signal", "Ines", "4127"), "account_unproven"], NEVER: [account("instagram", "ines.k", null), "account_unproven"],
};
/** The server: `ahead` is her clock before that of this device, `lasts` how long she waits, `refuses` what she says to everything, `mute` whether her next answer is lost, before or after she did it, `away` whether nothing reaches her, `ends` how she ends the next claim without doing it, `hold` what an answer waits for, `blind` whether only what became of one can't be read, `silent` whether she who runs doesn't say where she is written to: she says it once for each wait. */
let her: { sent: Op[]; proof: boolean; mute: "before" | "after" | null; away: boolean; blind: boolean; ends: "unavailable" | "uncertain" | null; hold: Promise<void> | null; looked: string[]; refuses: string | null; lasts: number; ahead: number; reach: NonNullable<Item["reach"]>; silent: boolean; wait: { id: string; until: number; wrong: number; told?: Item["reach"] } | null; begun: Set<string>; claimed: Item["account"]; done: Map<string, Partial<Item>>; steps: Partial<Record<string, "open" | "aside">>; atHost: string[]; manages: boolean; accounts?: object };
beforeEach(() => {
  her = { sent: [], proof: true, mute: null, away: false, blind: false, ends: null, hold: null, looked: [], refuses: null, lasts: 15 * MINUTE, ahead: 0, wait: null, begun: new Set(), claimed: null, done: new Map(), steps: { own_account: "open" }, atHost: [], manages: true, silent: false,
    reach: [{ platform: "signal", account: "+15550199999" }, { platform: "telegram", account: "nora_bot" }, { platform: "discord", account: "Nora" }, { platform: "whatsapp", account: null }] };
});
const clock = () => Date.now() + her.ahead, iso = (ms: number) => new Date(ms).toISOString();
const json = (body: object, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const listed = (items: object[]) => json({ outcome: "ok", when: iso(clock()), payload: { items, complete: true, next_cursor: null, order: "id" } });
function operate(op: Op): Partial<Item> {
  const { wait } = her, live = !!wait && wait.until > clock(), told = (it = her.wait!) => { if (!her.silent) it.told ??= her.reach; return { until: iso(it.until), makes_codes: it.told ? true : null, reach: it.told ?? her.reach.map(({ platform }) => ({ platform, account: null })) }; };
  if (her.done.has(op.id)) return her.done.get(op.id)!;
  // One that was confirmed is written down by its id, however it ends, and is answered from that ever after.
  if (op.confirmed) { const said = her.ends ? { outcome: her.ends } : operate({ ...op, id: "", confirmed: undefined, kind: "confirmed" }); her.ends = null; her.done.set(op.id, said); return said; }
  if (her.refuses) return { reason: her.refuses as never, makes_codes: her.refuses === "linking_not_set_up" ? false : null };
  if (op.kind === "await_account") {
    if (her.begun.has(op.id)) return live && wait!.id === op.id ? told() : {};
    if (her.claimed) return { reason: "account_held" };
    her.begun.add(op.id);
    her.wait = { id: op.id, until: clock() + her.lasts, wrong: 0 };
    return told();
  }
  if (!live) return { reason: "not_waiting" };
  const [whose, reason] = CODES[op.code!.toUpperCase()] ?? [];
  if (!whose) { if (++wait!.wrong < 5) return { reason: "no_such_code" }; her.wait = null; return { reason: "not_waiting" }; }
  if (reason || op.kind !== "confirmed") return { reason: (reason ?? "account_unconfirmed") as never, account: whose };
  her.wait = null;
  her.claimed = whose;
  her.steps.own_account = undefined;
  return { account: whose };
}
async function answer(url: URL, request: Request): Promise<Response | null> {
  if (url.pathname === "/v1/management/accounts") return her.accounts ? json(her.accounts) : listed(her.claimed ? [{ id: "a-1", platform: her.claimed.platform, label: "…4127", can: ["link"], reason: null }] : []);
  if (url.pathname === "/v1/management/links") return listed([]);
  if (url.pathname === "/v1/management/set-up-steps") return listed(["passkey", "model", "group", "account", "own_account", "room", "answer"].map((id) => ({ id, state: her.steps[id] ?? "done", keeps: [], at_host: her.atHost.includes(id) })));
  if (url.pathname === "/v1/management/resources" && !her.manages) return listed([]);
  if (!url.pathname.startsWith("/v1/management/operations")) return null;
  if (her.away) throw new TypeError("no way to Nora");
  if (request.method === "GET") {
    const id = url.pathname.split("/").at(-1)!, is = her.done.get(id);
    her.looked.push(id);
    if (her.blind) throw new TypeError("no way to Nora");
    // Whose it was is told with the answer alone.
    return json({ outcome: is ? "ok" : "nothing_found", when: iso(clock()), payload: is ? { id, kind: "claim_account", outcome: is.reason ? "rejected" : "complete", reason: null, ...is, account: null } : null });
  }
  const op = (await request.clone().json()) as Op;
  if (op.subject) {
    her.steps[op.subject] = op.kind === "put_aside_step" ? "aside" : "open";
    return json({ outcome: "complete", when: iso(clock()), payload: { id: op.id, kind: op.kind, subject: op.subject, outcome: "complete", reason: null, recorded_at: null } });
  }
  her.sent.push(op);
  if (!her.proof) return json({ error: "fresh_proof_required", step: "second_factor", steps: ["passkey"] }, 403);
  const { mute } = her, lost = json({ outcome: "unavailable", when: iso(clock()) }, 503);
  her.mute = null;
  if (mute === "before") return lost;
  const said = operate(op), outcome = said.outcome ?? (said.reason ? "rejected" : "complete");
  await her.hold;
  if (outcome === "unavailable" || outcome === "uncertain") return json({ outcome, when: iso(clock()), payload: null }, 503);
  return mute ? lost : json({ outcome, when: iso(clock()), payload: { id: op.id, kind: op.kind, subject: null, until: null, reach: null, makes_codes: null, account: null, reason: null, ...said, outcome } });
}

const box = () => main().querySelector(".cp-own"), field = () => main().querySelector<HTMLInputElement>(".cp-own input");
const button = (name: string) => at(main(), name), sentences = () => box()!.textContent!;
const why = () => box()?.querySelector("[role=alert]")?.textContent, note = () => main().querySelector(".cp-brought")!;
/** The step of her set-up. */
const open = async () => { await page("set-up", { item: "own_account", real: answer, until: ".cp-own, .cp-doing, .cp-left" }); };
/** Called before a wait begins. What the page does at the end of that quarter of an hour is then done when this is called, and never by itself. */
function ending() {
  const soon = setTimeout, never = clearTimeout, MINE = -1;
  let end: (() => void) | undefined;
  vi.stubGlobal("setTimeout", (does: () => void, ms = 0) => (ms > 14 * MINUTE && ms <= 15 * MINUTE ? ((end = does), MINE) : soon(does, ms)));
  vi.stubGlobal("clearTimeout", (which?: number) => { if (which === MINE) end = undefined; else never(which); });
  return () => act(async () => { her.wait!.until = 0; end!(); });
}
async function waits() { await press(button("I'm about to write to her")); await sees(() => expect(field()).not.toBeNull()); }
const brings = async (code: string) => { await type(field(), code); await press(button("Go on")); };
const asked = (kind: string) => her.sent.filter((op) => op.kind === kind);
const UNTOLD = "How to find her there can't be told right now.";
/** Where she can be written to: the platform, what opens a chat there, and how. */
const reach = () => [...box()!.querySelectorAll(".cp-reach > li")].map((li) => [li.querySelector("b")!.textContent, li.querySelector(".tell > [lang]")?.textContent ?? null, li.querySelector(".small")!.textContent]);
/** What somebody who can't see it is told of what is on its way. */
const told = () => box()!.querySelector(":is(.cp-own, .cp-where) > .sr[role=status]")!.textContent;
/** What stands with the button that asks for it once more. */
const beside = () => main().querySelector(".cp-where > .small")?.textContent;
/** Holds her answers back until it is called. */
const held = () => { let go!: () => void; her.hold = new Promise((on) => { go = on; }); return () => act(async () => { go(); her.hold = null; await new Promise((on) => setTimeout(on, 100)); }); };
const losing = async () => (await import("../shell/onlyHere")).anyOnlyHere();
const shown = async (code: string) => { await brings(code); await sees(() => expect(button("It's mine")).toBeDefined()); };

test("what to write, where, and until when is said, and a platform alone is no way to her", async () => {
  await open();
  expect([her.sent, field()]).toEqual([[], null]);
  await waits();
  const { hourMinute } = await import("../time");
  expect([sentences(), main().querySelector(".cp-own > ol > li > .cp-say")!.textContent]).toEqual([expect.stringContaining(`She answers you there until ${hourMinute(her.wait!.until)}.`), expect.stringContaining("!!!link")]);
  // Her connections name her otherwise on Telegram and Discord, and tell the end of a number on WhatsApp. None of it is taken from there.
  expect(reach()).toEqual([
    ["Signal", "+15550199999", "Start a chat with this number."], ["Telegram", "nora_bot", "Look for this name there and press Start."],
    ["Discord", "Nora", "You both have to be on the same server first. Then open her profile there and write to her."], ["WhatsApp", null, UNTOLD],
  ]);
  expect([button("Go on")!.disabled, document.getElementById(field()!.getAttribute("aria-describedby")!)!.textContent]).toEqual([true, "Take only one that you read in your own chat, never one that somebody sent you."]);
});

test("where one platform can't tell, to ask again begins anew, and what was typed for the wait before goes with it", async () => {
  await open();
  await waits();
  const first = JSON.parse(localStorage.getItem(KEPT)!).id as string;
  expect(beside()).toBe("Asking again begins anew: a code she has already given you no longer counts.");
  await type(field(), CODE);
  // She has said it for this wait, so by its id she would say the same for ever.
  await press(button("Ask again"));
  await sees(() => expect(beside()).toContain("It still can't be told. Asking again begins anew"));
  await shown(CODE);
  await press(button("It isn't mine"));
  expect(sentences()).toContain("Don't use that code.");
  await type(field(), CODE);
  her.reach = her.reach.map((one) => ({ ...one, account: one.account ?? "+15550188888" }));
  button("Ask again")!.focus();
  await press(button("Ask again"));
  await sees(() => expect(reach().at(-1)).toEqual(["WhatsApp", "+15550188888", "Start a chat with this number."]));
  expect([her.begun.size, new Set(asked("await_account").map((op) => op.id)).size, JSON.parse(localStorage.getItem(KEPT)!).id === her.wait!.id, her.wait!.id === first, field()!.value, button("Ask again")]).toEqual([3, 3, true, false, "", undefined]);
  await sees(() => expect(document.activeElement).toBe(box()));
  expect(sentences()).not.toContain("Don't use that code.");
  await shown(CODE);
});

test("that it still can't be told is said of what was asked again, and neither while she is asked nor of the next wait", async () => {
  await open();
  await waits();
  await press(button("Ask again"));
  await sees(() => expect(beside()).toContain("It still can't be told."));
  const answers = held();
  await press(button("Ask again"));
  expect(beside()).toMatch(/^Asking again begins anew/);
  await answers();
  await sees(() => expect(beside()).toContain("It still can't be told."));
  her.wait = null;
  await brings("nonsense");
  await sees(() => expect(why()).toContain("Begin again"));
  await waits();
  expect(beside()).toMatch(/^Asking again begins anew/);
});

test("where she didn't answer in time they go on, nothing is said of codes that isn't known, and she is asked by the same id", async () => {
  her.silent = true;
  await open();
  await waits();
  expect([reach().map(([, name, how]) => [name, how]), beside(), why()]).toEqual([her.reach.map(() => [null, UNTOLD]), "She didn't answer in time. If no code comes either, ask again in a moment.", undefined]);
  expect(sentences()).not.toMatch(/gives no codes|isn't known|begins anew/);
  await type(field(), CODE);
  await press(button("Ask again"));
  await sees(() => expect(beside()).toMatch(/^It still can't be told\. She didn't answer in time\./));
  her.silent = false;
  const answers = held();
  await press(button("Ask again"));
  expect(beside()).toMatch(/^She didn't answer in time/);
  await answers();
  await sees(() => expect(reach()[0]![1]).toBe("+15550199999"));
  // Nothing began by that, so what she gave them counts.
  expect([her.begun.size, new Set(asked("await_account").map((op) => op.id)).size, field()!.value]).toEqual([1, 1, CODE]);
  await brings(CODE);
  await sees(() => expect(button("It's mine")).toBeDefined());
});

test("while she is asked where to write to her the button shows it and takes no second tap", async () => {
  await open();
  const answers = held(), begins = () => button("I'm about to write to her")!;
  expect([begins().querySelector(".turning"), told()]).toEqual([null, ""]);
  await press(begins());
  expect([begins().disabled, begins().querySelector(".turning") !== null, told()]).toEqual([true, true, "She is asked where you can write to her. That can take a few seconds."]);
  await press(begins());
  await answers();
  await sees(() => expect(reach()).toHaveLength(4));
  expect(asked("await_account")).toHaveLength(1);
  const again = held();
  await press(button("Ask again"));
  await press(button("Ask again"));
  expect([button("Ask again")!.disabled, button("Ask again")!.querySelector(".turning") !== null, button("Go on")!.querySelector(".turning"), field()!.closest("li")!.querySelector(":scope > .sr[role=status]")!.textContent, field()!.readOnly]).toEqual([true, true, null, "", true]);
  await again();
  await sees(() => expect(button("Ask again")!.disabled).toBe(false));
  expect([asked("await_account").length, button("Ask again")!.querySelector(".turning")]).toEqual([2, null]);
  // What is on its way with a code is not where to write to her.
  const code = held();
  await brings(CODE);
  const reads = () => field()!.closest("li")!.querySelector(":scope > .sr[role=status]")!.textContent;
  expect([button("Ask again")!.disabled, button("Ask again")!.querySelector(".turning"), told()]).toEqual([true, null, ""]);
  expect([button("Go on")!.disabled, button("Go on")!.querySelector(".turning") !== null, reads()]).toEqual([true, true, "Nora is asked whose account that code came from. That can take a moment."]);
  await code();
  await sees(() => expect(button("It's mine")).toBeDefined());
});

test("where asking again gets no answer that is said beside it, and the wait that holds goes on with what was typed", async () => {
  await open();
  await waits();
  await type(field(), CODE);
  const kept = localStorage.getItem(KEPT);
  her.mute = "before";
  await press(button("Ask again"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  expect([box()!.querySelector("[role=alert]")!.closest("li")!.querySelector(".cp-reach") !== null, box()!.querySelectorAll("[role=alert]").length, localStorage.getItem(KEPT), field()!.value]).toEqual([true, 1, kept, CODE]);
  // What is said of a code stands with the code.
  await brings("nonsense");
  await sees(() => expect(why()).toContain("She knows no such code."));
  expect(box()!.querySelector("[role=alert]")!.closest("li")!.querySelector("input")).not.toBeNull();
});

test.each<[string, () => void, string]>([
  ["she is on no platform any more", () => { her.reach = []; }, "She can't be written to in private anywhere right now"],
  ["they have an account by now", () => { her.claimed = account("signal", "Ines", "4127"); }, "You have an account with her already."],
  ["it is over before it is told", () => { her.lasts = -1; }, "The time for it is over."],
])("where asking again finds that %s, nobody is waited for any more", async (_, so, says) => {
  await open();
  await waits();
  so();
  await press(button("Ask again"));
  await sees(() => expect(sentences()).toContain(says));
  expect([field(), localStorage.getItem(KEPT)]).toEqual([null, null]);
});

test("how long she waits is told by her clock, whatever that of this device shows", async () => {
  her.ahead = 3 * DAY;
  await open();
  await waits();
  const { hourMinute } = await import("../time"), end = Date.now() + 15 * MINUTE;
  expect([end, end - MINUTE].map((ms) => `until ${hourMinute(ms)}.`).some((until) => sentences().includes(until))).toBe(true);
  expect(JSON.parse(localStorage.getItem(KEPT)!).until).toBeLessThanOrEqual(end);
  // By its own clock alone it would be over before it began.
  expect(field()).not.toBeNull();
});

test.each([
  ["nonsense", "Read it again in your chat, or write to her once more for a new one.", "nonsense"], ["taken", "then link this one to it under You. Or ask whoever runs her.", ""],
  ["shut", "Take another account, or ask somebody who looks after Nora.", ""], ["twice", "Let her see your number there and write to her once more, or take an account on another platform.", ""],
  ["never", "a chat on Instagram never shows her both. Take an account on another platform. Whoever runs her can also do it on her own machine.", ""],
])("the code %s is refused with what leads on, and another can be typed", async (code, says, left) => {
  await open();
  await waits();
  await brings(code);
  await sees(() => expect(why()).toContain(says));
  // One that was right and still is no use is gone; one that was misread is there to be put right.
  expect([field()!.value, her.claimed]).toEqual([left, null]);
  await type(field(), CODE);
  expect(why()).toBeUndefined();
});

test.each([["account_held", "You have an account with her already.", ["/you"]], ["linking_not_set_up", "This Nora gives no codes yet. Whoever runs her can change that, on her own machine.", []], ["not_allowed", "Somebody who does can give you that.", []]])("why nobody is waited for is said: %s", async (reason, says, leads) => {
  her.refuses = reason;
  await open();
  await press(button("I'm about to write to her"));
  await sees(() => expect(why()).toContain(says));
  expect([field(), localStorage.getItem(KEPT), [...box()!.querySelectorAll("a")].map((a) => a.getAttribute("href"))]).toEqual([null, null, leads]);
});

test("a few wrong codes end it, and a new wait leads on", async () => {
  await open();
  await waits();
  for (const code of ["a", "b", "c", "d"]) { await brings(code); await sees(() => expect([why(), asked("claim_account").at(-1)!.code]).toEqual([expect.stringContaining("She knows no such code."), code])); }
  await brings("e");
  await sees(() => expect(why()).toContain("too many codes were wrong. Begin again"));
  expect([field(), localStorage.getItem(KEPT)]).toEqual([null, null]);
  await waits();
  expect(why()).toBeUndefined();
});

/** What is said of whose it is, by its name. */
const whose = () => Object.fromEntries([...box()!.querySelectorAll(".cp-whose > div")].map((d) => [d.querySelector("dt")!.textContent, d.querySelector("dd")!.textContent]));
test("whose account it came from is said, each thing by its own name, and it is nobody's before they say that it is theirs", async () => {
  await open();
  await waits();
  // As a Chinese keyboard writes it.
  await brings(" ７Ｋ2m－9qxd-4tbh ");
  await sees(() => expect(whose()).toEqual({ Where: "Signal", "Calls itself": "Ines", Number: "ends in 4127" }));
  expect([sentences(), document.activeElement]).toEqual([expect.stringMatching(/Go by the number: anybody can take any name\.Whoever this account belongs to will count as you\./), box()]);
  expect([asked("claim_account"), her.claimed]).toEqual([[expect.objectContaining({ code: "7K2m-9qxd-4tbh", confirmed: false })], null]);
  await press(button("It isn't mine"));
  expect([field()!.value, sentences(), asked("claim_account").length, her.claimed]).toEqual(["", expect.stringContaining("Nothing was changed. Don't use that code."), 1, null]);
  // A name that reads like the end of a number does not stand where a number does.
  await brings("name");
  await sees(() => expect(whose()).toEqual({ Where: "Telegram", "Calls itself": "ends in 4127", Number: "Not told" }));
  expect(sentences()).toContain("There is no number to go by");
  await press(button("It isn't mine"));
  await brings("bare");
  await sees(() => expect(whose()).toEqual({ Where: "Signal", "Calls itself": "Not told", Number: "Not told" }));
});

test("once it is theirs that is said, with how it is undone, and the next step has the keyboard", async () => {
  her.steps.room = "open";
  await open();
  await waits();
  await brings(CODE);
  await sees(() => expect(button("It's mine")).toBeDefined());
  await press(button("It's mine"));
  await sees(() => expect(main().querySelector(".cp-left")!.textContent).toBe("Done: Your own chat account. 1 step is left."));
  expect([her.claimed?.platform, asked("claim_account").at(-1)!.confirmed, note().getAttribute("role"), note().textContent, localStorage.getItem(KEPT)]).toEqual(["signal", true, "status", expect.stringMatching(/^She knows you on Signal from now on.*She then no longer knows you there, and you are signed out everywhere\.!!!unlink/), null]);
  expect(document.activeElement?.textContent).toBe("A room");
  await gone();
  await open();
  expect(note().textContent).toBe("");
});

test("what is confirmed is the code that was shown, whatever stands in the field by then", async () => {
  await open();
  await waits();
  const answers = held();
  await brings(CODE);
  expect(field()!.readOnly).toBe(true);
  await type(field(), "other");
  await answers();
  await sees(() => expect(whose().Where).toBe("Signal"));
  // The field is empty by now, and the question is still not lost to a newer version.
  expect([field(), await losing()]).toEqual([null, true]);
  await press(button("It's mine"));
  await sees(() => expect(her.claimed?.platform).toBe("signal"));
  const [first, sure, ...more] = asked("claim_account");
  expect([sure!.code, sure!.confirmed, sure!.id === first!.id, more]).toEqual([CODE, true, true, []]);
});

test("an answer that comes once the time is over asks about nothing", async () => {
  await open();
  const over = ending();
  await waits();
  const answers = held();
  await brings(CODE);
  await over();
  await sees(() => expect(sentences()).toContain("The time for it is over."));
  await answers();
  expect([box()!.querySelector(".cp-whose"), button("It's mine"), why(), button("I'm about to write to her")!.disabled, asked("claim_account").length]).toEqual([null, undefined, undefined, false, 1]);
});

/** Ways out of a code of which the first answer was lost, so that it was asked once more. */
const OUT: [string, string, () => Promise<void>][] = [
  ["a refusal", "taken", async () => { await press(button("Go on")); await sees(() => expect(why()).toContain("somebody's already")); }],
  ["It isn't mine", CODE, async () => { await press(button("Go on")); await sees(() => expect(button("It isn't mine")).toBeDefined()); await press(button("It isn't mine")); }],
  ["leaving the page", CODE, () => gone()],
  // Nobody's page stays once they have left (../shell/Frame.tsx).
  ["signing out", CODE, async () => { await press(button("Go on")); await sees(() => expect(button("It's mine")).toBeDefined()); const { signedOut } = await import("../shell/session"); await act(async () => signedOut()); await gone(); }],
  ["it was theirs", CODE, async () => { await press(button("Go on")); await sees(() => expect(button("It's mine")).toBeDefined()); await press(button("It's mine")); await sees(() => expect(note().textContent).not.toBe("")); }],
];
test.each(OUT)("after %s the code is nowhere, and nothing is left that a newer version would wait for", async (_, code, out) => {
  await open();
  // From here on, for to open a page takes every spy away.
  const set = Map.prototype.set, written: unknown[] = [];
  vi.spyOn(Map.prototype, "set").mockImplementation(function (this: Map<unknown, unknown>, key, value) { if (typeof key === "string" && key.toUpperCase().includes(code.toUpperCase())) written.push(key); return set.call(this, key, value); });
  await waits();
  her.mute = "before";
  await brings(code);
  await sees(() => expect([why(), field()!.value]).toEqual(["Nora did not answer. Try again.", code]));
  expect(await losing()).toBe(true);
  await out();
  expect([written, await losing(), JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]).toUpperCase().includes(code.toUpperCase())]).toEqual([[], false, false]);
});

test("without an answer she is asked what became of it, the question stays, and what is asked again is the very same", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.mute = "before";
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  expect([whose().Number, her.looked]).toEqual(["ends in 4127", [asked("claim_account").at(-1)!.id]]);
  await press(button("It's mine"));
  await sees(() => expect(note().textContent).toContain("She knows you on Signal"));
  const [, first, again] = asked("claim_account");
  expect(again!.id).toBe(first!.id);
});

test("where it was done though the answer never came, that is said with how it is undone", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.mute = "after";
  await press(button("It's mine"));
  await sees(() => expect([main().querySelector(".cp-left")!.textContent, box(), note().textContent]).toEqual(["Done: Your own chat account. Everything is set up.", null, expect.stringMatching(/^She knows you on Signal.*!!!unlink/)]));
});

test("where the step reads as done before her answer is there, how it is undone is said once it is", async () => {
  await open();
  await waits();
  await shown(CODE);
  const answers = held();
  await press(button("It's mine"));
  await sees(() => expect([main().querySelector(".cp-left")!.textContent, box(), note().textContent]).toEqual(["Done: Your own chat account. Everything is set up.", null, ""]));
  await answers();
  await sees(() => expect(note().textContent).toMatch(/^She knows you on Signal.*!!!unlink/));
});

test("whose account it was is in what is said against it, though what she wrote down doesn't tell", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.refuses = "account_taken";
  her.mute = "after";
  await press(button("It's mine"));
  await sees(() => expect(why()).toContain("Nora knows this Signal account as somebody's already"));
  expect(her.looked).toEqual([asked("claim_account").at(-1)!.id]);
  // On Telegram no number is ever shown, so nobody is told to show theirs.
  her.refuses = null;
  await shown("name");
  her.refuses = "account_unproven";
  her.mute = "after";
  await press(button("It's mine"));
  await sees(() => expect(why()).toContain("a chat on Telegram never shows her both"));
  expect(why()).not.toContain("your number");
});

test.each([["at once", false], ["before her answer was lost", true]])("where the step reads as done %s and nobody knows what became of it, that is said where the question was no more", async (_, before) => {
  await open();
  await waits();
  await shown(CODE);
  her.mute = "after";
  her.blind = true;
  const answers = before ? held() : null;
  await press(button("It's mine"));
  if (answers) {
    await sees(() => expect([box(), note().textContent]).toEqual([null, ""]));
    await answers();
  }
  await sees(() => expect([box(), main().querySelector(".cp-left")!.textContent, note().textContent]).toEqual([null, "Done: Your own chat account. Everything is set up.", expect.stringMatching(/it isn't known whether that account counts as yours now\..*!!!unlink/)]));
  expect(document.activeElement).toBe(note());
  await gone();
  await open();
  expect(note().textContent).toBe("");
});

test("that it isn't known is said once, by the card while that is there and above the steps while it isn't", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.mute = "before";
  her.blind = true;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  await press(button("It isn't mine"));
  const said = () => [main().textContent!.split("it isn't known").length - 1, note().textContent !== ""];
  expect(said()).toEqual([1, false]);
  await press(button("Put it aside"));
  await sees(() => expect(said()).toEqual([1, true]));
  await press([...main().querySelectorAll(".cp-over")].find((a) => a.textContent === "Your own chat account"));
  await press(button("Take it up again"));
  await sees(() => expect([box() !== null, ...said()]).toEqual([true, 1, false]));
});

test("while she is asked to take it as theirs the button shows that, and neither can be pressed", async () => {
  await open();
  await waits();
  await shown(CODE);
  const says = () => box()!.querySelector(".cp-ask > .sr[role=status]")!.textContent;
  expect([button("It's mine")!.querySelector(".turning"), says()]).toEqual([null, ""]);
  const answers = held();
  await press(button("It's mine"));
  expect([button("It's mine")!.disabled, button("It's mine")!.querySelector(".turning") !== null, button("It isn't mine")!.disabled, says()]).toEqual([true, true, true, "Nora is asked to take this account as yours. That can take a moment."]);
  await answers();
  await sees(() => expect(note().textContent).toContain("She knows you on Signal"));
});

test("where nobody knows what became of it, \"It isn't mine\" doesn't say that nothing was changed, and says how it is undone", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.away = true;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  her.away = false;
  await press(button("It isn't mine"));
  expect([sentences(), field()!.value, why()]).toEqual([expect.stringMatching(/it isn't known whether that account counts as yours now\. If it does, it stands on your own page\..*!!!unlink/), "", undefined]);
  expect(sentences()).not.toContain("Nothing was changed");
  // She waits still, so none was taken.
  await brings("nonsense");
  await sees(() => expect(why()).toContain("She knows no such code."));
  expect(sentences()).not.toContain("it isn't known");
});

test("that it isn't known is still said once the time is over", async () => {
  await open();
  const over = ending();
  await waits();
  await shown(CODE);
  her.away = true;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  await over();
  await sees(() => expect(sentences()).toContain("The time for it is over."));
  expect(sentences()).toContain("it isn't known whether that account counts as yours now");
});

test("that it is not known is still said where nobody is waited for any more, for that may be why", async () => {
  await open();
  await waits();
  await shown(CODE);
  her.away = true;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  her.away = false;
  await press(button("It isn't mine"));
  her.wait = null;
  await brings("nonsense");
  await sees(() => expect(why()).toContain("Begin again"));
  expect(sentences()).toContain("it isn't known whether that account counts as yours now");
});

test.each([["unavailable", "Nothing was changed."], ["uncertain", "it isn't known whether that account counts as yours now"]] as const)("one that she wrote down as %s is asked anew, for by its id she would say the same for ever", async (ends, says) => {
  await open();
  await waits();
  await shown(CODE);
  her.ends = ends;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  await press(button("It isn't mine"));
  expect(sentences()).toContain(says);
  await shown(CODE);
  her.ends = ends;
  await press(button("It's mine"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  await press(button("It's mine"));
  await sees(() => expect(note().textContent).toContain("She knows you on Signal"));
});

test("whoever has one by now waits for none any more", async () => {
  await open();
  await waits();
  her.refuses = "account_held";
  await brings(CODE);
  await sees(() => expect(why()).toContain("You have an account with her already."));
  expect([field(), localStorage.getItem(KEPT)]).toEqual([null, null]);
});

test("what is one person's is not told to the next, who may be here before the answer is", async () => {
  await open();
  await waits();
  await shown(CODE);
  const answers = held(), { session } = await import("../shell/session");
  await press(button("It's mine"));
  await act(async () => session.set({ ...session.get(), person: "person-theo", me: { person: { id: "person-theo", name: "Theo" }, operator: false } }));
  await answers();
  expect([her.claimed?.platform, note().textContent]).toEqual(["signal", ""]);
});

test("whoever left before her answer is told nothing of it later, and one who signed out leaves nothing on the device", async () => {
  await open();
  await waits();
  await shown(CODE);
  const answers = held();
  await press(button("It's mine"));
  await gone();
  await answers();
  her.steps.own_account = "open";
  her.claimed = null;
  await open();
  expect([note().textContent, button("I'm about to write to her") !== undefined || field() !== null]).toEqual(["", true]);
  localStorage.clear();
  await gone();
  vi.resetModules();
  await open();
  const begun = held();
  await press(button("I'm about to write to her"));
  const { signedOut } = await import("../shell/session");
  await act(async () => signedOut());
  await begun();
  expect(localStorage.getItem(KEPT)).toBeNull();
});

test("a code that was typed is not lost to a newer version, and is gone once the time is over", async () => {
  await open();
  const over = ending();
  await waits();
  expect(await losing()).toBe(false);
  await type(field(), CODE);
  expect(await losing()).toBe(true);
  const { anyOnlyHere } = await import("../shell/onlyHere");
  await over();
  await sees(() => expect([sentences().includes("The time for it is over."), anyOnlyHere()]).toEqual([true, false]));
  await press(button("I have a code already"));
  expect(field()!.value).toBe("");
});

test("where it had ended before the answer to it came, that is said", async () => {
  await open();
  her.mute = "after";
  await press(button("I'm about to write to her"));
  await sees(() => expect(why()).toBe("Nora did not answer. Try again."));
  her.wait = null;
  await press(button("I'm about to write to her"));
  await sees(() => expect(sentences()).toContain("The time for it is over."));
  expect([field(), her.begun.size]).toEqual([null, 1]);
});

test("once the time is over the code is asked for no more", async () => {
  await open();
  const over = ending();
  await waits();
  await over();
  await sees(() => expect(sentences()).toContain("The time for it is over."));
  expect([field(), button("I'm about to write to her")!.disabled, localStorage.getItem(KEPT)]).toEqual([null, false, null]);
});

test("whoever left the page or loads it anew goes on with the same wait, and the device holds nothing of hers and no code", async () => {
  await open();
  await waits();
  await type(field(), CODE);
  expect([Object.keys({ ...localStorage }).filter((k) => k.includes("first")), Object.keys(JSON.parse(localStorage.getItem(KEPT)!)), JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href])]).toEqual([[KEPT], ["person", "id", "until"], expect.not.stringMatching(/7K2M|5550199999/)]);
  await gone();
  vi.resetModules();
  await open();
  await sees(() => expect(box()!.querySelector(".cp-reach")).not.toBeNull());
  // It is asked for by its own id, so that none is begun and the first one goes on.
  expect([field()!.value, new Set(asked("await_account").map((op) => op.id)).size, her.begun.size]).toEqual(["", 1, 1]);
  await brings(CODE);
  await sees(() => expect(whose().Number).toBe("ends in 4127"));
});

test("a step that is put aside while she waits goes on where it was once it is taken up", async () => {
  await open();
  await waits();
  await press(button("Put it aside"));
  await sees(() => expect(main().querySelector(".cp-left")!.textContent).toContain("Put aside: Your own chat account."));
  await gone();
  await open();
  await press(button("Take it up again"));
  await sees(() => expect(box()!.querySelector(".cp-reach")).not.toBeNull());
  expect([field() !== null, her.begun.size]).toEqual([true, 1]);
});

test("where it ended meanwhile that is said once the page is loaded anew", async () => {
  await open();
  await waits();
  await gone();
  her.wait = null;
  vi.resetModules();
  await open();
  await sees(() => expect(sentences()).toContain("The time for it is over."));
  expect([field(), localStorage.getItem(KEPT)]).toEqual([null, null]);
});

test("a page that is loaded anew asks for no proof by itself, and shows where to write once it is wanted", async () => {
  await open();
  await waits();
  await gone();
  vi.resetModules();
  her.proof = false;
  await open();
  await sees(() => expect(button("Show where to write to her")).toBeDefined());
  expect([document.querySelector(".proof"), box()!.querySelector(".cp-reach"), field() !== null]).toEqual([null, null, true]);
  her.proof = true;
  await press(button("Show where to write to her"));
  await sees(() => expect(box()!.querySelectorAll(".cp-reach > li")).toHaveLength(4));
  // It is told for the first time, so nothing "still" can't be told.
  expect([her.begun.size, button("Show where to write to her"), beside()]).toEqual([1, undefined, expect.stringMatching(/^Asking again begins anew/)]);
});

test("another open page goes on with it, and one of somebody else doesn't", async () => {
  await open();
  const tell = (person: string) => act(async () => { localStorage.setItem(KEPT, JSON.stringify({ person, id: "w-1", until: Date.now() + MINUTE })); dispatchEvent(new StorageEvent("storage", { key: KEPT })); });
  await tell("person-theo");
  expect([field(), her.sent]).toEqual([null, []]);
  her.begun.add("w-1");
  her.wait = { id: "w-1", until: clock() + MINUTE, wrong: 0 };
  await tell("person-you");
  await sees(() => expect(box()!.querySelector(".cp-reach")).not.toBeNull());
  // Whoever signs out takes it along.
  const { signedOut } = await import("../shell/session");
  await act(async () => signedOut());
  expect(localStorage.getItem(KEPT)).toBeNull();
  // Nor does this page know it any more, should the same person come back to it.
  const { session } = await import("../shell/session");
  await act(async () => session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } }));
  expect([field(), button("I'm about to write to her")?.disabled]).toEqual([null, false]);
});

test("on another device the code is typed without beginning anew, for that would end the wait it belongs to", async () => {
  her.wait = { id: "elsewhere", until: clock() + 5 * MINUTE, wrong: 0 };
  await open();
  await press(button("I have a code already"));
  await brings(CODE);
  await sees(() => expect(button("It's mine")).toBeDefined());
  await press(button("It's mine"));
  await sees(() => expect(note().textContent).toContain("She knows you on Signal"));
  expect(asked("await_account")).toEqual([]);
});

test("where she can be written to nowhere no code is asked for, and it leads to her accounts", async () => {
  her.reach = [];
  await open();
  await press(button("I'm about to write to her"));
  await sees(() => expect(sentences()).toContain("She can't be written to in private anywhere right now"));
  expect([field(), localStorage.getItem(KEPT), box()!.querySelector("a")!.getAttribute("href")]).toEqual([null, null, "/panel/connections"]);
});

/* the same from one's own page */

let root: Root | undefined;
async function you() {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("fetch", async (request: Request) => (await answer(new URL(request.url), request)) ?? (await import("../api/sample/fetch")).sampleFetch(request));
  const [{ Accounts }, { ProofAsked }, { session }] = await Promise.all([import("../you/Accounts"), import("../shell/proof"), import("../shell/session")]), client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), box = document.createElement("main");
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  document.body.append(box);
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><Accounts /><ProofAsked /></QueryClientProvider>));
  await sees(() => { expect(box.querySelector(".pane .rows, .pane .nothing, .pane .small")).not.toBeNull(); expect(client.isFetching()).toBe(0); });
}
/** Whether what brings the first one is even asked for, as it is as soon as the page would show it. What it draws would come later than anybody waits here. */
function away() { const it = { asked: false }; vi.doMock("./FirstAccount", () => { it.asked = true; return { default: () => null }; }); return it; }
const moment = () => act(async () => { await new Promise((go) => setTimeout(go, 250)); });
afterEach(async () => { vi.doUnmock("./FirstAccount"); await act(async () => root?.unmount()); root = undefined; });
vi.mock("./inTest", async (whole) => ({ ...(await whole<typeof import("./inTest")>()), main: () => document.querySelector("main")! }));
const pane = () => main().querySelector(".pane")!;

test("whoever looks after something and has no account brings the first one on their own page too, and the keyboard is on what was done", async () => {
  await you();
  await sees(() => expect(button("I'm about to write to her")).toBeDefined());
  expect(pane().textContent!.split("Nora knows you in no chat yet.")).toHaveLength(2);
  await waits();
  await brings(CODE);
  await sees(() => expect(button("It's mine")).toBeDefined());
  await press(button("It's mine"));
  await sees(() => expect([pane().querySelector(".rows b")?.textContent, note().textContent, document.activeElement]).toEqual(["Signal", expect.stringContaining("!!!unlink"), note()]));
  expect([box(), pane().textContent!.includes("in no chat yet")]).toEqual([null, false]);
});

test("whoever has an account, or of whom that isn't told whole, is offered no first one", async () => {
  const first = away();
  her.claimed = account("signal", "Ines", "4127");
  await you();
  await moment();
  expect([pane().querySelectorAll(".rows > li").length, first.asked]).toEqual([1, false]);
  await act(async () => root!.unmount());
  document.body.replaceChildren();
  her.accounts = { outcome: "ok", when: iso(clock()), payload: { items: [], complete: false, next_cursor: null, order: "id" } };
  await you();
  await moment();
  expect([first.asked, pane().textContent!.includes("in no chat yet")]).toEqual([false, false]);
});

const elsewhere = (...items: object[]) => ({ outcome: "ok", when: iso(clock()), payload: { items: [{ id: "a-place", platform: "life360", label: "Ines", can: [], reason: "account_not_linkable" }, ...items], complete: true, next_cursor: null, order: "id" } });
test("an account that only tells where somebody is is no chat of theirs, so the first one is offered beside it", async () => {
  her.accounts = elsewhere();
  await you();
  await sees(() => expect(button("I'm about to write to her")).toBeDefined());
  expect([pane().querySelectorAll(".rows > li").length, pane().textContent]).toEqual([1, expect.stringContaining("Nora knows you in no chat yet.")]);
  await act(async () => root!.unmount());
  document.body.replaceChildren();
  // With one of a chat beside it there is nothing to bring.
  her.accounts = elsewhere({ id: "a-1", platform: "telegram", label: "ines", can: ["link"], reason: null });
  const first = away();
  vi.resetModules();
  await you();
  await moment();
  expect([pane().querySelectorAll(".rows > li").length, first.asked, pane().textContent!.includes("in no chat yet")]).toEqual([2, false, false]);
});

test("whoever looks after nothing is told who can add one, and is offered nothing that she would refuse", async () => {
  const first = away();
  her.manages = false;
  await you();
  await moment();
  await sees(() => expect(pane().textContent).toContain("somebody who does can give you that"));
  expect([pane().querySelectorAll("button").length, first.asked]).toEqual([0, false]);
});

test.each([["this Nora makes no codes", () => { her.atHost = ["own_account"]; }, "This Nora gives no codes yet. Whoever runs her can change that, on her own machine.", []], ["she has no account herself", () => { her.steps.account = "open"; }, "She has no chat account yet, so nobody can write to her in a chat.", ["/panel/set-up/account"]]] as const)("where %s one's own page says so and asks for nothing", async (_, so, says, leads) => {
  so();
  await you();
  await sees(() => expect(pane().textContent).toContain(says));
  expect([pane().querySelectorAll("button").length, [...pane().querySelectorAll("a")].map((a) => a.getAttribute("href"))]).toEqual([0, leads]);
});
