import { expect, test } from "vitest";
import { holding, holdings, holdingWords } from "./holdings";
import { UNIT } from "./sample/common";

const since = "2000-01-01T00:00:00Z";

test("pages follow each other by the place that Nora gives, and what is still open is a list of its own", async () => {
  const first = (await holdings({ unit: UNIT, since, cursor: null, limit: 3 })).payload!, next = (await holdings({ unit: UNIT, since, cursor: first.next_cursor, limit: 3 })).payload!;
  const both = (await holdings({ unit: UNIT, since, cursor: null, limit: 6 })).payload!;
  expect([...first.items, ...next.items]).toEqual(both.items);
  const earlier = (await holdings({ unit: UNIT, since, until: both.items[2]!.at!, cursor: null, limit: 2 })).payload!;
  expect(earlier.items.map((r) => r.id)).toEqual(both.items.slice(2, 4).map((r) => r.id));
  const open = (await holdings({ unit: UNIT, open: true, cursor: null, limit: 1_000 })).payload!;
  expect(open.items.length).toBeGreaterThan(0);
  expect(open.items.every((r) => r.state === "open" || r.form === "situation")).toBe(true);
});

test("rows asked for by name come with their words, one of them alone with its unit, and one that is not there is nothing", async () => {
  const [a, b] = (await holdings({ unit: UNIT, open: true, cursor: null, limit: 2 })).payload!.items;
  const named = (await holdingWords(UNIT, [a!.id, "nobody", b!.id])).payload!;
  expect(named.items.map((r) => [r.id, r.words, !!r.text])).toEqual([[a!.id, "sent", true], [b!.id, "sent", true]]);
  expect((await holding(a!.id)).payload).toMatchObject({ id: a!.id, unit: UNIT, text: named.items[0]!.text });
  expect(await holding("nobody")).toMatchObject({ outcome: "nothing_found", payload: null });
});
