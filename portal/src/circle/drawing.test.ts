import { afterEach, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import type { MapPlace } from "../api/proposed";
import type { City } from "../map/city";
import type { Route } from "../map/routes";
import { weekOf } from "./data";
import { nowMs } from "../now";
import { drawing } from "./drawing";
import { here } from "./here";
import { atTime, change, dateOf, MINUTE, seek, startView, view } from "./moment";
import { SILENCE, type Heard } from "./movement";
import { signal } from "./signal";

vi.stubGlobal("matchMedia", () => ({ matches: true }));
afterEach(() => view.set(startView));

const people = [{ id: "a", name: "A" }, { id: "b", name: "B" }];
const start = atTime(-1, 600), iso = (ms: number) => new Date(ms).toISOString();
/** Everybody's trip on the same morning: four positions a minute apart, and after a long silence two more. */
const trips = people.map((person, i): Schemas["Trip"] => ({
  id: person.id, person, from_place: null, to_place: null, since: iso(start), until: iso(start + 5 * MINUTE + 2 * SILENCE), previously_seen_at: null, guesses: null, kind: "unknown",
  line: [0, 1, 2, 3, 4 + (2 * SILENCE) / MINUTE, 5 + (2 * SILENCE) / MINUTE].map((min) => ({ latitude: 22.2 + i / 10, longitude: 114 + min / 1000, accuracy_m: null, taken_at: iso(start + min * MINUTE) })),
}));
const week = weekOf({ places: [], events: [], days: [{ date: dateOf(-1), part: "whole", stays: [], trips, together: [] }] }, null);

/** What is drawn of routes at a minute of that morning, on a map that draws nothing itself. */
function drawnAt(minute: number, who: string | null) {
  let routes: Route[] = [];
  const city = new Proxy({ setRoutes: (all: Route[]) => { routes = all; }, free: { left: 0, top: 0, right: 0, bottom: 0 }, project: () => [0, 0], toward: () => null }, { get: (own, name) => own[name as keyof typeof own] ?? (() => undefined) });
  signal.set({ down: null, complete: true, sharing: null, heard: new Map(people.map((p) => [p.id, { at: Date.now(), place: [0, 0], stale: false, driving: false, where: null, stay: null }])) });
  seek(start + minute * MINUTE);
  change({ who });
  drawing(document.createElement("div"), city as unknown as City, () => week).frame(16);
  return routes.map((r) => [r.line[0]![1], r.line.length, Math.round((r.until / r.run.at(-1)!) * 100)]);
}

test("the routes of a day are drawn for the one person who is opened, and never for everyone at once", () => {
  expect(drawnAt(2, null)).toEqual([]);
  expect(drawnAt(3, "a")).toEqual([[22.2, 4, 100]]);
  expect(drawnAt(3, "b")).toEqual([[22.3, 4, 100]]);
});

test("a route goes up to the moment shown, and over a silence nothing is drawn", () => {
  expect(drawnAt(1.5, "a")).toEqual([[22.2, 4, 50]]);
  expect(drawnAt(6, "a")).toEqual([[22.2, 4, 100]]);
  expect(drawnAt(5 + (2 * SILENCE) / MINUTE, "a")).toEqual([[22.2, 4, 100], [22.2, 2, 100]]);
});

test("those who are at a place stand on its mark as one group, and whoever is on the way or was lost does not", () => {
  const all = ["a", "b", "c", "d"].map((id) => ({ id, name: id })), home = { id: "home", name: "Home", kind: "home", people: [], unit: null, room: null, radius_m: 80, at: [0, 0] } as unknown as MapPlace;
  const root = document.createElement("div");
  root.innerHTML = `<button data-place="home"><span>Home</span></button>` + all.map(({ id }) => `<button data-person="${id}"><i class="hd"></i><b>${id}</b></button>`).join("");
  const heard = new Map(all.map(({ id }, i): [string, Heard] => [id, { at: nowMs() - (id === "d" ? 3_600_000 : 0), place: [i / 10_000, 0], stale: id === "d", driving: id === "c", where: { id: "home", name: "Home" }, stay: null }]));
  signal.set({ down: null, complete: true, sharing: null, heard });
  const now = weekOf({ places: [home], events: [], days: [] }, all.map((person) => ({ person, newest: heard.get(person.id)! })));
  const rings: { lit: boolean }[][] = [];
  const city = new Proxy({ setRings: (lit: { lit: boolean }[]) => rings.push(lit), free: { left: -500, top: -500, right: 500, bottom: 500 }, project: ([x, y]: number[]) => [x! * 1e6, y! * 1e6], toward: () => null }, { get: (own, name) => own[name as keyof typeof own] ?? (() => undefined) });
  const draw = drawing(root, city as unknown as City, () => now);
  draw.frame(16);
  expect([...here.get()]).toEqual([["home", ["a", "b"]]]);
  expect([...root.querySelectorAll(".housed")].map((el) => (el as HTMLElement).dataset.person)).toEqual(["a", "b"]);
  expect(rings.at(-1)!.map(({ lit }) => lit)).toEqual([true]);
  // One whose signal is lost stands beside them, and none of the faces covers another's words.
  expect(root.querySelector('[data-person="d"]')!.classList.contains("quiet")).toBe(true);
  // They leave, and the place is quiet again.
  signal.set({ ...signal.get(), heard: new Map([...heard].map(([id, h]) => [id, { ...h, where: null }])) });
  draw.frame(16);
  expect([here.get().size, root.querySelectorAll(".housed").length, rings.at(-1)]).toEqual([0, 0, []]);
});
