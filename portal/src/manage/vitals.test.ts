import { expect, test } from "vitest";
import type { HealthPart, Interruption } from "../api/proposed";
import { atPresent, days, DAYS, faults, grouped } from "./vitals";

const NOW = new Date(2026, 5, 20, 18).getTime(), HOUR = 3_600_000;
const iso = (hours: number) => new Date(NOW - hours * HOUR).toISOString();
const part = (more: Partial<HealthPart> = {}): HealthPart => ({ id: "platform.signal", state: "ok", reason: null, since: null, last_event_at: null, recorded_since: iso(24 * 20), ...more });
const gap = (state: Interruption["state"], from: number, until: number | null): Interruption => ({ state, reason: null, from: iso(from), until: until === null ? null : iso(until) });
/** The last days as one letter each, today last: works, slow, cut, or nobody measured it. */
const drawn = (items: Interruption[], more: Partial<HealthPart> = {}, complete = true) =>
  days(part(more), { items, complete }, NOW).map((d) => (d.state === null ? "." : { ok: "o", degraded: "s", unavailable: "x" }[d.state])).join("");

test("a day is what a part was for more than a few minutes, and today counts only as far as it has come", () => {
  expect(drawn([])).toBe(".".repeat(DAYS - 21) + "o".repeat(21));
  const items = [
    gap("unavailable", 1, null), // today, and still so
    gap("unavailable", 30, 30 - 4 / 60), // yesterday, for four minutes
    gap("unavailable", 92, 88), // from before midnight until after it, three days ago
    gap("degraded", 144, 143), // six days ago
    gap("degraded", 192, 191.95), gap("unavailable", 191.95, 191.9), // eight days ago, three minutes slow and three down
  ];
  expect(drawn(items).slice(-10)).toBe("ososoxxoox");
});

test("what nobody measured is never drawn as working", () => {
  expect(drawn([], { recorded_since: null })).toBe(".".repeat(DAYS));
  // Nothing was heard for most of a day, and for an hour of another.
  expect(drawn([gap("unknown", 24 + 17, 24 + 3), gap("unknown", 24 * 3 + 1, 24 * 3)]).slice(-5)).toBe("ooo.o");
  // Ten hours are most of a day that is eighteen hours old.
  expect(drawn([gap("unknown", 10, null)]).slice(-2)).toBe("o.");
  // An answer that was cut short knows nothing from before its last row.
  expect(drawn([gap("degraded", 49, 48)], {}, false).slice(-5)).toBe("..soo");
  expect(drawn([], {}, false)).toBe(".".repeat(DAYS));
});

test("an answer that has grown old says nothing of now", () => {
  const read = (minutes: number) => ({ outcome: "ok" as const, when: iso(minutes / 60), payload: [part(), part({ id: "model", state: "unavailable", reason: "refused" })] });
  expect(atPresent(read(4), NOW).map((p) => p.state)).toEqual(["ok", "unavailable"]);
  expect(atPresent(read(6), NOW)).toEqual([part({ state: "unknown", since: iso(0.1) }), part({ id: "model", state: "unknown", since: iso(0.1) })]);
});

test("parts stand in the order people think of them, with one this page does not know at the end", () => {
  const all = ["sign_in", "tomorrow", "reflection", "platform.whatsapp", "voice", "social", "model", "platform.discord", "activity", "positions"].map((id) => part({ id }));
  expect(grouped(all).map(([group, parts]) => [group, ...parts.map((p) => p.id)])).toEqual([
    ["hears", "platform.discord", "platform.whatsapp", "voice"], ["thinks", "model", "reflection"], ["reaches", "positions", "activity", "social"], ["enters", "sign_in"], ["other", "tomorrow"],
  ]);
});

test("every kind of trouble is named, the worst first", () => {
  const all = [part({ id: "a", state: "unknown" }), part({ id: "b", state: "degraded" }), part({ id: "c" }), part({ id: "d", state: "unavailable" }), part({ id: "e", state: "degraded" })];
  expect(faults(all).map((f) => [f.state, ...f.parts.map((p) => p.id)])).toEqual([["unavailable", "d"], ["degraded", "b", "e"], ["unknown", "a"]]);
  expect(faults([part()])).toEqual([]);
});
