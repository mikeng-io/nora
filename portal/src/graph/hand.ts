// What a hand does to the graph: it is drawn along by the day it was taken at, brought nearer
// around the finger or the pointer, and a row it rests on answers.
import { dayAt } from "./eye";
import type { Knot } from "./model";
import type { Scene } from "./scene";

/** How far around a pointer rows are thought of as next, in pixels. */
const AROUND = 80;

/** `over` hears which row the pointer is on, and which are around it, nearest first; `take` which one was pressed. */
export function hand(el: HTMLElement, scene: Scene, over: (k: Knot | null, around?: Knot[]) => void, take: (k: Knot | null) => void): () => void {
  const fingers = new Map<number, { x: number; y: number }>();
  let dragged = false, down = { x: 0, y: 0 }, speed = 0, at = 0;
  const place = (e: MouseEvent) => { const b = el.getBoundingClientRect(); return { x: e.clientX - b.left, y: e.clientY - b.top }; };
  const within = (e: PointerEvent) => (e.pointerType === "touch" ? 34 : 26);
  const on: { [K in "pointerdown" | "pointermove" | "pointerup" | "pointercancel" | "pointerleave"]: (e: PointerEvent) => void } = {
    pointerdown(e) {
      if (e.button) return;
      el.setPointerCapture(e.pointerId);
      down = place(e);
      fingers.set(e.pointerId, down);
      dragged = fingers.size > 1;
      [speed, at] = [0, e.timeStamp];
      scene.halt();
    },
    pointermove(e) {
      const p = place(e), was = fingers.get(e.pointerId);
      if (!was) {
        if (e.pointerType === "touch" || scene.flying) return;
        const around = scene.near(p.x, p.y, AROUND);
        return over(around.find((o) => o.off < within(e))?.k ?? null, around.map((o) => o.k));
      }
      const other = [...fingers].find(([id]) => id !== e.pointerId)?.[1];
      if (other) {
        const apart = (q: { x: number; y: number }) => Math.max(20, Math.hypot(q.x - other.x, q.y - other.y));
        scene.zoom(apart(p) / apart(was), (p.x + other.x) / 2, 0, (p.y + other.y) / 2);
      } else {
        if (!dragged && Math.hypot(p.x - down.x, p.y - down.y) < 6) return;
        if (!dragged) over(null);
        dragged = true;
        scene.pull(dayAt(scene.eye, was.x, 0, 0), p.x);
        speed = speed * 0.6 + ((p.x - was.x) / Math.max(1, e.timeStamp - at)) * 0.4;
        at = e.timeStamp;
      }
      fingers.set(e.pointerId, p);
    },
    pointerup(e) {
      if (!fingers.delete(e.pointerId) || fingers.size) return;
      const p = place(e);
      if (!dragged) take(scene.near(p.x, p.y, within(e)).find((o) => o.off < within(e))?.k ?? null);
      else if (e.timeStamp - at < 90) scene.glide(p.x, speed);
    },
    pointercancel(e) { fingers.delete(e.pointerId); },
    // Whoever goes on to a matter's name has it lit before this is heard.
    pointerleave(e) { if (!fingers.size && !(e.relatedTarget as Element | null)?.closest?.(".ggoing button")) over(null); },
  };
  const wheel = (e: WheelEvent) => {
    e.preventDefault();
    const { x, y } = place(e);
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) scene.pull(dayAt(scene.eye, x, 0, 0), x - e.deltaX);
    else scene.zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.011 : 0.0022)), x, 0, y);
    // The picture moved under a pointer that did not, so what it was on is not said any more.
    over(null);
  };
  for (const [k, l] of Object.entries(on)) el.addEventListener(k, l as EventListener);
  el.addEventListener("wheel", wheel, { passive: false });
  return () => {
    for (const [k, l] of Object.entries(on)) el.removeEventListener(k, l as EventListener);
    el.removeEventListener("wheel", wheel);
  };
}
