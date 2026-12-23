import { useLayoutEffect, useRef, type RefObject } from "react";
import { still } from "../thread/pace";

const IN = "cubic-bezier(.2, 0, 0, 1)";

/** Rows that changed places slide to where they now are, and a new one rises into its own. */
export function useSettle(list: RefObject<HTMLElement | null>, keys: string[]) {
  const was = useRef<Map<string, number> | null>(null);
  const order = keys.join();
  useLayoutEffect(() => {
    const now = new Map<string, number>();
    [...(list.current?.children ?? [])].forEach((row, i) => {
      const key = keys[i]!, top = (row as HTMLElement).offsetTop, before = was.current?.get(key);
      now.set(key, top);
      if (!was.current || still() || !row.animate) return;
      if (before === undefined) row.animate([{ opacity: 0, transform: "translateY(12px)" }, {}], { duration: 320, easing: IN });
      else if (before !== top) row.animate([{ transform: `translateY(${before - top}px)` }, {}], { duration: 320, easing: IN });
    });
    was.current = now;
  }, [order]);
}

/** A song's cloth goes from where it was found to where it will wait, or towards it when that is off the screen. */
export function carry(from: Element, to: Element | null) {
  if (!to || still() || !from.animate) return;
  const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
  const flown = from.cloneNode(true) as HTMLElement;
  flown.setAttribute("aria-hidden", "true");
  Object.assign(flown.style, { position: "fixed", zIndex: "40", left: `${a.left}px`, top: `${a.top}px`, width: `${a.width}px`, height: `${a.height}px`, margin: "0", pointerEvents: "none" });
  document.body.append(flown);
  const x = b.left - a.left, y = Math.min(b.top, innerHeight + 40) - a.top;
  flown.animate([
    { transform: "none" },
    { transform: `translate(${x * 0.35}px, ${y * 0.35 - 36}px) scale(1.16) rotate(-3deg)`, offset: 0.4 },
    { transform: `translate(${x}px, ${y}px) scale(.6)`, opacity: 0.2 },
  ], { duration: 560, easing: "cubic-bezier(.4, 0, .2, 1)" }).finished.finally(() => flown.remove());
}
