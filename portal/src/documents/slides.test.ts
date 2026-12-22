import { describe, expect, it } from "vitest";
import type { Node, Root } from "../blocks/blocks";
import { readingOf } from "./address";
import { keyTo, slidesOf, swiped } from "./slides";

const note = (title: string): Node => ({ type: "Note", props: { title } });
const section = (title?: string, ...children: Node[]): Node => ({ type: "Section", props: { title }, children });
const doc = (...children: Node[]): Root => ({ type: "Page", props: { title: "Doc" }, children });

describe("a document as slides", () => {
  it("opens with what stands before the first section, and gives each section what follows it", () => {
    const [a, b, one, two, after] = [note("a"), note("b"), section("One", section("Within")), section(), note("after")];
    const slides = slidesOf(doc(a, b, one, after, two));
    expect(slides.map((s) => s.title)).toEqual(["Doc", "One", "Doc"]);
    expect(slides.map((s) => s.parts)).toEqual([[doc(a, b)], [one, after], [two]]);
  });
  it("has none when nothing divides it", () => expect(slidesOf(doc(note("a")))).toEqual([]));

  const key = (name: string, more: object = {}) => ({ key: name, shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, ...more });
  it.each([["ArrowRight", 3], ["PageDown", 3], [" ", 3], ["ArrowLeft", 1], ["ArrowUp", 1], ["Home", 0], ["End", 4], ["Escape", null], ["a", null]])("goes by the keyboard: %s", (name, to) => expect(keyTo(key(name), 2, 5)).toBe(to));
  it("stays within its slides, goes back with shift, and leaves the browser's own keys alone", () => {
    expect([keyTo(key("ArrowRight"), 4, 5), keyTo(key("ArrowLeft"), 0, 5), keyTo(key(" ", { shiftKey: true }), 2, 5), keyTo(key("ArrowLeft", { altKey: true }), 2, 5), keyTo(key("ArrowRight", { metaKey: true }), 2, 5)]).toEqual([4, 0, 1, null, null]);
  });
  it("goes by a finger that moves across, and not by one that scrolls", () => expect([swiped(-80, 10), swiped(80, 10), swiped(-30, 0), swiped(-80, 200)]).toEqual([1, -1, 0, 0]));

  it("is kept in the address, whose older form still opens", () => {
    expect([{ slide: 3 }, { slide: "3", version: "2" }, { view: "present" }, { view: "present", slide: "4" }, { slide: "0", version: "x" }, { version: -1 }].map(readingOf)).toEqual([{ slide: 3 }, { slide: 3, version: 2 }, { slide: 1 }, { slide: 4 }, {}, {}]);
  });
});
