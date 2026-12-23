import type { Node, Root } from "../blocks/blocks";

export type Slide = { title: string; parts: Node[] };

/**
 * A document one section a slide: first its opening, with all that stands before the first section, then each
 * top-level section with what follows it. One without a section has nothing to divide, and no slides.
 */
export function slidesOf(root: Root): Slide[] {
  const heads = root.children.flatMap((child, i) => (child.type === "Section" ? [i] : []));
  if (!heads.length) return [];
  const { title } = root.props as { title: string };
  return [
    { title, parts: [{ ...root, children: root.children.slice(0, heads[0]) } as Node] },
    ...heads.map((at, i) => ({ title: (root.children[at]!.props as { title?: string }).title ?? title, parts: root.children.slice(at, heads[i + 1]) })),
  ];
}

const NEXT = ["ArrowRight", "ArrowDown", "PageDown", " "], BACK = ["ArrowLeft", "ArrowUp", "PageUp"];
type Key = Pick<KeyboardEvent, "key" | "shiftKey" | "altKey" | "ctrlKey" | "metaKey">;
/** The slide a key goes to from the one it is at, or null for a key that is not the slides' own, such as the browser's. */
export function keyTo(e: Key, at: number, all: number): number | null {
  if (e.altKey || e.ctrlKey || e.metaKey) return null;
  const to = e.key === "Home" ? 0 : e.key === "End" ? all - 1 : BACK.includes(e.key) || (e.key === " " && e.shiftKey) ? at - 1 : NEXT.includes(e.key) ? at + 1 : null;
  return to === null ? null : Math.min(all - 1, Math.max(0, to));
}

/** Which way a finger that moved this far asks to go: back, on, or nowhere when it was short or was scrolling. */
export const swiped = (dx: number, dy: number): -1 | 0 | 1 => (Math.abs(dx) < 50 || Math.abs(dx) <= Math.abs(dy) ? 0 : dx < 0 ? 1 : -1);
