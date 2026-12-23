import { afterEach, expect, test } from "vitest";
import { en } from "../i18n/en";
import { COLOURS, DRAWN, EYES, face, hue, HUES, looks, MOUTHS, SHAPES, type Look } from "./looks";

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
  const strange = { hue: null, shape: "<script>", eyes: "laser", mouth: "beak" } as unknown as Look;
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

test("every word Nora keeps a look in draws its own part, and has a name", () => {
  const drawn = (svg: string, part: string) => new RegExp(`x-${part}-(\\w+)-`).exec(svg)?.[1];
  const parts = [["shape", SHAPES, "face"], ["eyes", EYES, "eyes"], ["mouth", MOUTHS, "mouth"]] as const;
  for (const [chosen, all, part] of parts) {
    const seen = all.map((word) => drawn(face("person-a", { hue: null, shape: null, eyes: null, mouth: null, [chosen]: word }, "x"), part));
    expect(seen).toEqual(all.map((word) => (DRAWN as Partial<Record<string, string>>)[word] ?? word));
    expect(new Set(seen).size).toBe(all.length);
    for (const word of all) expect(en).toHaveProperty([`look.${chosen}.${word}`]);
  }
  // Each word of the drawing that is spelled otherwise comes from one word of Nora's only.
  const own: readonly string[] = [...SHAPES, ...EYES, ...MOUTHS];
  expect(Object.keys(DRAWN).filter((word) => !own.includes(word))).toEqual([]);
  expect(new Set(Object.values(DRAWN)).size).toBe(Object.keys(DRAWN).length);
  expect(COLOURS).toHaveLength(HUES.length);
  for (const colour of COLOURS) expect(en).toHaveProperty([`look.colour.${colour}`]);
});
