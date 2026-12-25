import { expect, test } from "vitest";
import type { MapPlace } from "../api/proposed";
import { weekOf } from "./data";

const pier = { id: "place-pier", name: "The pier", at: [1, 2] } as MapPlace;
const week = weekOf({ places: [pier], events: [], days: [] }, null), point = { lat: 4, lng: 3 };

test("an event lies at its saved places the viewer may see and at those Nora found, and nowhere else", () => {
  expect(week.spotsOf({ places: [{ id: "place-pier", name: "Pier", point: null, words: null }, { id: null, name: "Cedar Hall", point, words: "Cedar Hall" }, { id: null, name: "Willow Yard", point: null, words: "Willow Yard" }] })).toEqual([
    { key: "place-pier", name: "The pier", at: [1, 2], saved: true }, { key: "1:3,4", name: "Cedar Hall", at: [3, 4], saved: false },
  ]);
  // Two of one building are two.
  const two = week.spotsOf({ places: ["Cedar Hall", "Willow Yard"].map((name) => ({ id: null, name, point, words: name })) });
  expect(new Set(two.map((s) => s.key)).size).toBe(2);
  // One that was saved is told by what was saved alone, also where the viewer may not see it.
  expect(week.spotsOf({ places: [{ id: "place-hidden", name: "A flat", point, words: null }] })).toEqual([]);
});
