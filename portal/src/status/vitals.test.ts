import { expect, onTestFinished, test, vi } from "vitest";
import { ok, page } from "../api/sample/common";
import { days, DAYS, type Interruption } from "./before";
import { atPresent, faults, grouped, standOf, type HealthPart } from "./vitals";
import { zone } from "../zone";

const NOW = new Date(2026, 5, 20, 18).getTime(), HOUR = 3_600_000;
const iso = (hours: number) => new Date(NOW - hours * HOUR).toISOString();
const part = (more: Partial<HealthPart> = {}): HealthPart => ({ id: "platform.signal", state: "ok", reason: null, since: null, last_event_at: null, first_recorded_at: iso(24 * 20), ...more });
const gap = (state: Interruption["state"], from: number, until: number | null): Interruption => ({ state, reason: null, since: iso(from), until: until === null ? null : iso(until) });
/** The last days as one letter each, today last: works, slow, cut, or nobody measured it. */
const drawn = (items: Interruption[], more: Partial<HealthPart> = {}, told = 0, since = 24 * 90) =>
  days(part(more), { items, covers: { since: iso(since), until: iso(told) } }, NOW).map((d) => (d.state === null ? "." : { ok: "o", degraded: "s", unavailable: "x" }[d.state])).join("");

test("a day is what a part was for more than a few minutes, and today counts only as far as it has come", () => {
  // Of the first day only six hours were measured.
  expect(drawn([])).toBe(".".repeat(DAYS - 20) + "o".repeat(20));
  const items = [
    gap("unavailable", 1, null), // today, and still so
    gap("unavailable", 30, 30 - 4 / 60), // yesterday, for four minutes
    gap("unavailable", 92, 88), // from before midnight until after it, three days ago
    gap("degraded", 144, 143), // six days ago
    gap("degraded", 192, 191.95), gap("unavailable", 191.95, 191.9), // eight days ago, three minutes slow and three down
  ];
  expect(drawn(items).slice(-10)).toBe("ososoxxoox");
});

test("the days are the group's own, wherever they are looked at", () => {
  const home = zone.get(), now = Date.parse("2026-10-25T17:00:00Z");
  onTestFinished(() => { vi.unstubAllEnvs(); zone.set(home); });
  vi.stubEnv("TZ", "Europe/London"); zone.set("Asia/Hong_Kong");
  const last = days(part(), { items: [], covers: { since: "2026-10-01T00:00:00Z", until: new Date(now).toISOString() } }, now).slice(-2);
  expect(last.map((d) => new Date(d.at).toISOString())).toEqual(["2026-10-24T16:00:00.000Z", "2026-10-25T16:00:00.000Z"]);
});

test("what nobody measured is never drawn as working", () => {
  expect(drawn([], { first_recorded_at: null })).toBe(".".repeat(DAYS));
  // Nothing was heard for most of a day, and for an hour of another.
  expect(drawn([gap("unknown", 24 + 17, 24 + 3), gap("unknown", 24 * 3 + 1, 24 * 3)]).slice(-5)).toBe("ooo.o");
  // Ten hours are most of a day that is eighteen hours old.
  expect(drawn([gap("unknown", 10, null)]).slice(-2)).toBe("o.");
  // More stretches than fit move the beginning of what the answer speaks for.
  expect(drawn([gap("degraded", 49, 48)], {}, 0, 49).slice(-5)).toBe("..soo");
});

test("of what came after her last answer nothing is known, and what was still so then is not drawn any further", () => {
  // Two days old, it was given at six in the evening, so most of that day was measured; at six in the morning it was not.
  expect(drawn([], {}, 48).slice(-5)).toBe("ooo..");
  expect(drawn([], {}, 60).slice(-5)).toBe("oo...");
  expect(drawn([gap("unavailable", 50, null)], {}, 48).slice(-5)).toBe("oox..");
  const until = (ms: number) => ({ items: [], covers: { since: iso(24 * 90), until: new Date(ms).toISOString() } });
  // At six in the morning today is six hours long, and all of it was measured.
  const six = new Date(2026, 5, 20, 6).getTime();
  expect(days(part(), until(six), six).at(-1)!.state).toBe("ok");
  // Just after midnight nothing of today was measured yet.
  expect(days(part(), until(new Date(2026, 5, 19, 23, 59).getTime()), new Date(2026, 5, 20, 0, 3).getTime()).slice(-2).map((d) => d.state)).toEqual(["ok", null]);
});

test("a fault that was recorded is shown on a day of which most was not measured", () => {
  expect(drawn([gap("unavailable", 24 + 17, 24 + 6), gap("unknown", 24 + 6, 24 - 6)]).slice(-3)).toBe("oxo");
});

test("an answer that has grown old says nothing of now", () => {
  const read = (minutes: number) => ok(page([part(), part({ id: "model", state: "unavailable", reason: "refused" })]), iso(minutes / 60));
  expect(atPresent(read(4), NOW).map((p) => p.state)).toEqual(["ok", "unavailable"]);
  expect(atPresent(read(6), NOW)).toEqual([part({ state: "unknown", since: iso(0.1) }), part({ id: "model", state: "unknown", since: iso(0.1) })]);
});

test("a state that this page does not know yet is not checked, and never down, whatever is said beside it", () => {
  const later = { state: "resting" as never, since: iso(1) };
  expect([standOf({ ...later, reason: null }), standOf({ ...later, reason: "signed_out" }), standOf({ state: "unavailable", reason: "tired" as never })]).toEqual(["unchecked", "unchecked", "down"]);
  // For all that asks about it, it is as one that nobody can tell of.
  const [now] = atPresent(ok(page([part({ ...later, reason: "refused" })]), iso(0)), NOW);
  expect([now!.state, now!.reason, now!.since]).toEqual(["unknown", null, null]);
});

test("parts stand in the order people think of them, with one this page does not know at the end", () => {
  const all = ["sign_in", "tomorrow", "reflection", "messages", "platform.whatsapp", "voice", "social", "model", "platform.discord", "activity", "positions"].map((id) => part({ id }));
  expect(grouped(all).map(([group, parts]) => [group, ...parts.map((p) => p.id)])).toEqual([
    ["hears", "platform.discord", "platform.whatsapp", "messages", "voice"], ["thinks", "model", "reflection"], ["reaches", "positions", "activity", "social"], ["enters", "sign_in"], ["other", "tomorrow"],
  ]);
});

test("every kind of trouble is named, the worst first", () => {
  const all = [part({ id: "a", state: "unknown" }), part({ id: "b", state: "degraded" }), part({ id: "c" }), part({ id: "d", state: "unavailable" }), part({ id: "e", state: "degraded" })];
  expect(faults(all).map((f) => [f.stand, ...f.parts.map((p) => p.id)])).toEqual([["down", "d"], ["slow", "b", "e"], ["unchecked", "a"]]);
  expect(faults([part()])).toEqual([]);
});
