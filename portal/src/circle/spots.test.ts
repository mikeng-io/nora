import { expect, test } from "vitest";
import type { MapPlace } from "../api/proposed";
import { weekOf } from "./data";

const pier = { id: "place-pier", name: "The pier", at: [1, 2] } as MapPlace;
const week = weekOf({ places: [pier], events: [], days: [] }, null), point = { lat: 4, lng: 3 };

test("an event lies at its saved places the viewer may see and at those Nora found, and nowhere else", () => {
  expect(week.spotsOf({ places: [{ id: "place-pier", name: "Pier", point: null, search: null }, { id: null, name: "Cedar Hall", point, search: "Cedar Hall" }, { id: null, name: "Willow Yard", point: null, search: "Willow Yard" }] })).toEqual([
    { key: "place-pier", name: "The pier", at: [1, 2], saved: true }, { key: "3,4", name: "Cedar Hall", at: [3, 4], saved: false },
  ]);
  // One that was saved is told by what was saved alone, also where the viewer may not see it.
  expect(week.spotsOf({ places: [{ id: "place-hidden", name: "A flat", point, search: null }] })).toEqual([]);
});
