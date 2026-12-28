import { useRouterState } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { hex } from "../map/gl";
import { isDark, useDark } from "../shell/dark";
import { DRIFT, onStill, still, watch, type Ease } from "./pace";
import { poseAfter, poseBehind, poseBeside, poseCorner, poseFor, poseFromClasp, poseFromCord, poseFromTie, poseUnder, tied } from "./poses";
import { far, onward, weaver, type Inks, type Pose } from "./strands";

const INKS: Record<"day" | "night", Inks> = {
  day: { thread: hex("#BFB6A5"), deep: hex("#9DB8E6"), copper: hex("#AF5321") },
  night: { thread: hex("#525B6C"), deep: hex("#4C597F"), copper: hex("#F4A16D") },
};

/** Where the page wants the ribbon now. */
function wanted(path: string): Pose {
  const knot = (path === "/sign-in" || path === "/set-up") && document.querySelector(".story li:last-child")?.getBoundingClientRect();
  if (knot && knot.height) return poseFromCord([knot.left + 8, knot.top + 12], innerWidth, innerHeight);
  const lowest = [...document.querySelectorAll(".gate > .box > :last-child, .gate > .story > :last-child, .prose > :last-child")]
    .map((el) => el.getBoundingClientRect())
    .filter((r) => r.height)
    .reduce<number | null>((low, r) => (low === null ? r.bottom : Math.max(low, r.bottom)), null);
  if (lowest !== null) return poseUnder(lowest + scrollY, innerWidth, innerHeight);
  const main = document.querySelector(".main")?.getBoundingClientRect();
  const box = { left: main?.left ?? 0, top: 0, width: main?.width ?? innerWidth, height: innerHeight };
  const flower = path === "/nora" ? document.querySelector(".hail .rosette img") : null, clasp = flower?.getBoundingClientRect();
  // The tip of the emblem's right stamen, where the drawing has it.
  if (flower && clasp?.width) return { ...poseFromClasp([clasp.left + clasp.width * 0.72, clasp.top + scrollY + clasp.height * 0.43], box), on: flower };
  const stitch = document.querySelector(".begins .tie"), tie = stitch?.getBoundingClientRect(), words = document.querySelector(".begins .firstwords")?.getBoundingClientRect();
  if (stitch && tie?.width) return { ...poseFromTie([tie.left + tie.width / 2, tie.top + scrollY + tie.height / 2], words!.bottom + scrollY, box), on: stitch };
  const ends = (what: string) => { const at = document.querySelector(`.main > .in ${what}`); return at && at.getBoundingClientRect().bottom + scrollY; };
  const title = ends("h1") ?? 0, end = ends("> :last-child") ?? innerHeight;
  if (path === "/") return poseBeside(ends(".next-up") ?? ends(".top") ?? 0, title + 26, box);
  const card = path === "/you" && document.querySelector(".face-on")?.getBoundingClientRect();
  if (card) return poseBehind({ top: card.top + scrollY, height: card.height }, box);
  if (/^\/(documents|manage|settings)$/.test(path)) return innerHeight - end < 140 ? poseCorner(title, box) : poseAfter(end, box);
  if (/^\/(threads|people|rooms)\//.test(path)) {
    const [body, side] = [...document.querySelectorAll(".cols:last-child > *")].map((c) => c.getBoundingClientRect());
    // On a phone the first of the two has no box of its own.
    return innerHeight - end < 220 && side && body!.width && side.left > body!.right && side.bottom > body!.bottom + 160 ? poseAfter(body!.bottom + scrollY, box, side.left) : poseAfter(end, box);
  }
  return poseFor(path, box);
}

/** The thread behind the pages. It says nothing that the page does not, so it is hidden from who listens. */
export function Weave() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const path = useRouterState({ select: (s) => s.resolvedLocation?.pathname ?? s.location.pathname });
  const at = useRef(path);
  const wake = useRef(() => {});
  const dark = useDark();
  at.current = path;

  useEffect(() => {
    const el = canvas.current!;
    const first = weaver(el);
    if (!first) return;
    let weave = first, gone = false;
    // On the sign-in page the story is told first, and the thread leaves its last knot.
    let frame = 0, last = 0, time = 40, drawn = at.current === "/sign-in" || at.current === "/set-up" ? -0.7 : 0, beat = 0;
    let now: Pose | null = null, to: Pose | null = null;
    let ease: Ease = 0;
    /** Whether something on the page may lie elsewhere by now. To look costs the page its layout, so that is done only then. */
    let looked = 0, changed = true;
    /** How far down the page is, noted when it moves: to ask for it in a frame would have all of the page laid out first. */
    let down = scrollY;
    const hand = { x: 0, y: 0, tx: 0, ty: 0, held: 0, over: false };
    const fit = () => weave.fit(innerWidth, innerHeight, ease ? 1 : Math.min(devicePixelRatio, 2));
    const felt = watch((level) => { ease = level; fit(); });

    const paint = (t: number) => {
      frame = 0;
      const gap = last ? t - last : 16;
      const held = still() || ease === 2;
      if (!to || held || last === 0 || (++looked % 12 === 0 && changed)) { changed = false; to = wanted(at.current); }
      if (!now || held) now = to;
      const going = far(now, to) > 0.5 || drawn < 1 || hand.held > 0.01 || hand.over;
      if (beat) felt(t - beat);
      beat = t;
      // Following a hand or a change of page gets every frame there is.
      if (!held && !going && last && gap < DRIFT) { frame = requestAnimationFrame(paint); return; }
      last = t;
      const dt = Math.min(gap, 64) / 1000;
      if (held) drawn = 1;
      else {
        time += dt;
        drawn = Math.min(1, drawn + dt / 1.6);
        now = onward(now, to, 1 - Math.exp(-dt * 3.4));
        hand.held += ((hand.over ? 1 : 0) - hand.held) * (1 - Math.exp(-dt * 5));
        hand.x += (hand.tx - hand.x) * (1 - Math.exp(-dt * 9));
        hand.y += (hand.ty - hand.y) * (1 - Math.exp(-dt * 9));
      }
      const grown = 1 - (1 - Math.max(0, drawn)) ** 3;
      weave.draw({ ...now, line: now.line.map(([x, y]) => [x, y - down * now!.tied]) }, time, grown, [hand.x, hand.y, held ? 0 : hand.held]);
      if (!held && (now.shown > 0.004 || to.shown > 0.004) && !document.hidden) frame = requestAnimationFrame(paint);
      else last = beat = 0;
    };
    const ask = () => { if (!frame && !gone && !document.hidden) frame = requestAnimationFrame(paint); };
    const ink = () => { weave.ink(INKS[isDark() ? "night" : "day"]); to = null; ask(); };
    const resize = () => { fit(); to = null; ask(); };
    const move = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      if (hand.held < 0.02) { hand.x = e.clientX; hand.y = e.clientY; }
      hand.tx = e.clientX; hand.ty = e.clientY; hand.over = true;
      clearTimeout(rest);
      rest = window.setTimeout(leave, 1_600);
    };
    const leave = () => { hand.over = false; };
    let rest = 0;
    // The browser may take the drawing surface away, and gives it back empty.
    const lose = (e: Event) => { e.preventDefault(); gone = true; cancelAnimationFrame(frame); frame = last = beat = 0; };
    const regain = () => { gone = false; weave = weaver(el) ?? weave; resize(); ink(); };
    el.addEventListener("webglcontextlost", lose);
    el.addEventListener("webglcontextrestored", regain);
    // One that lies still, or had nowhere to be before the page came, looks no more by itself, so it looks again once what was still coming has settled.
    const settles = new MutationObserver(() => {
      changed = true;
      if (frame && !still() && ease !== 2) return;
      clearTimeout(settled);
      settled = window.setTimeout(ask, 200);
    });
    settles.observe(document.body, { childList: true, subtree: true });
    const sized = new ResizeObserver(() => { changed = true; });
    sized.observe(document.body);
    let settled = 0;
    wake.current = ink;
    resize();
    ink();
    addEventListener("resize", resize);
    addEventListener("pointermove", move, { passive: true });
    document.documentElement.addEventListener("pointerleave", leave);
    document.addEventListener("visibilitychange", ask);
    const off = onStill(ask), offTie = tied.subscribe(() => { to = null; ask(); });
    const scrolled = () => { down = scrollY; if (still()) ask(); };
    addEventListener("scroll", scrolled, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(rest);
      el.removeEventListener("webglcontextlost", lose);
      el.removeEventListener("webglcontextrestored", regain);
      removeEventListener("resize", resize);
      removeEventListener("pointermove", move);
      removeEventListener("scroll", scrolled);
      document.documentElement.removeEventListener("pointerleave", leave);
      document.removeEventListener("visibilitychange", ask);
      settles.disconnect();
      sized.disconnect();
      clearTimeout(settled);
      off();
      offTie();
      wake.current = () => {};
    };
  }, []);
  useEffect(() => wake.current(), [dark, path]);
  return <canvas ref={canvas} className="weave" aria-hidden="true" />;
}
