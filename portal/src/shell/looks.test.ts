import { afterEach, expect, test } from "vitest";
import { face, hue, HUES, looks } from "./looks";

afterEach(() => looks.set(new Map()));

test("a person has one face and one colour everywhere, and another person has their own", () => {
  expect(face("person-a", undefined, "x")).toBe(face("person-a", undefined, "x"));
  expect(face("person-a", undefined, "x")).not.toBe(face("person-b", undefined, "x"));
  expect(HUES).toContain(hue("person-a"));
});

test("what someone chose is what everyone sees, the line on the map too", () => {
  looks.set(new Map([["person-a", { hue: HUES[2]!, shape: null, eyes: null, mouth: null }]]));
  expect(hue("person-a")).toBe(HUES[2]);
  const part = (svg: string, name: string) => new RegExp(`x-${name}-(\\w+)-`).exec(svg)?.[1];
  const chosen = face("person-a", { hue: null, shape: "hexagon", eyes: "wink", mouth: "cat" }, "x");
  expect([part(chosen, "face"), part(chosen, "eyes"), part(chosen, "mouth")]).toEqual(["hexagon", "wink", "cat"]);
});

test("a choice this version does not know leaves their own face", () => {
  const strange = { hue: null, shape: "<script>", eyes: "laser", mouth: "beak" };
  expect(face("person-a", strange, "x")).toBe(face("person-a", undefined, "x"));
});

test("two faces on a page share no inner names, and take their colours from the page", () => {
  const ids = (svg: string) => [...svg.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
  const [one, two] = [face("person-a", undefined, "x"), face("person-a", undefined, "y")];
  expect(ids(one).length).toBeGreaterThan(0);
  expect(ids(one).filter((id) => ids(two).includes(id))).toEqual([]);
  expect(one).toContain("var(--face)");
  expect(one).not.toMatch(/#01010|#02020|#03030/);
});

test("a face carries only its drawing, and its eyes can move apart from it", () => {
  const svg = face("person-a", undefined, "x");
  expect(svg).not.toMatch(/<metadata|<script|\son\w+=/);
  expect(svg).toMatch(/<g class="eyes"><use[^>]*component="eyes"/);
});
