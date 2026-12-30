import { useCallback, useEffect, useRef, useState, type Dispatch, type KeyboardEvent, type RefObject, type SetStateAction } from "react";
import type { HoldingKind } from "../api/holdings";
import { useDark } from "../shell/dark";
import { night } from "../shell/theme";
import { hand } from "./hand";
import type { Held } from "./holdings";
import { mattersOf, type Graph, type Knot } from "./model";
import { scene, type Room, type Scene } from "./scene";
import { wayTo } from "./story";

/** How many of the rows around a pointer have their words read before it gets to them. */
const AROUND = 30;
/** How little room a row that is read needs beside one another, and how little the buttons over the picture need beside the list, in px. */
const TWO_COLUMNS = 560, BUTTONS = 420, ALL_BUTTONS = 600;

export type Place = ((s: Scene) => void) | null;
/** What each part of the page wants done whenever the picture was drawn, one for each part. */
type Places = Map<string, NonNullable<Place>>;
const keep = (places: Places, name: string, p: Place) => void (p ? places.set(name, p) : places.delete(name));

/** Where the words of each row that is read begin or end on the page, for its thread to go to. */
function pinsIn(root: HTMLElement, graph: Graph): Map<Knot, [number, number]> {
  const box = root.getBoundingClientRect(), pins = new Map<Knot, [number, number]>();
  for (const el of root.querySelectorAll<HTMLElement>("[data-pin]")) {
    const k = graph.of(el.dataset.pin!), at = el.getBoundingClientRect();
    if (k && !pins.has(k) && (at.width || at.height)) pins.set(k, [at.left + at.width / 2 - box.left, at.top + at.height / 2 - box.top]);
  }
  return pins;
}

/** What lies over the picture, so the eye looks past it. */
function roomIn(root: HTMLElement): Room & { read: number; free: number } {
  const box = root.getBoundingClientRect();
  const over = (name: string) => { const el = document.querySelector(name); return el && getComputedStyle(el).position === "sticky" && getComputedStyle(el).visibility !== "hidden" ? el.getBoundingClientRect() : null; };
  const wide = box.width > 759, list = wide ? root.querySelector(".glist")?.getBoundingClientRect() : null;
  const rail = Math.max(0, (over(".rail")?.right ?? box.left) - box.left), left = list ? Math.max(0, list.right - box.left) : rail;
  const right = Math.max(0, box.right - (over(".convo")?.left ?? box.right));
  // The key to the picture takes two rows on a phone.
  return { left, right, top: wide ? 76 : 186, bottom: wide ? 74 : 210, read: box.width - rail - right, free: box.width - left - right };
}

/** Marks where the page is too narrow to lay things side by side, which only the room that is free can tell, and says where the picture has its room. */
function fitted(root: HTMLElement): Room {
  const { read, free, ...room } = roomIn(root);
  root.toggleAttribute("data-slim", read < TWO_COLUMNS);
  root.toggleAttribute("data-tight", free < BUTTONS);
  root.toggleAttribute("data-snug", free < ALL_BUTTONS);
  // The kinds take a second line where there is little room, and the words above them make way.
  root.style.setProperty("--legend", `${root.querySelector<HTMLElement>(":scope > .legend")?.offsetHeight || 32}px`);
  return room;
}

type SceneArgs = {
  root: RefObject<HTMLDivElement | null>;
  canvas: RefObject<HTMLCanvasElement | null>;
  stage: RefObject<HTMLDivElement | null>;
  came: string;
  graph: Graph | null;
  held: Held | undefined;
  knot: Knot | undefined;
  told: Knot | undefined;
  over: Knot | null;
  setOver: Dispatch<SetStateAction<Knot | null>>;
  setNamed: Dispatch<SetStateAction<boolean>>;
  onGone: Dispatch<SetStateAction<boolean>>;
  listed: boolean;
  talking: boolean;
  kind: HoldingKind | null;
  away: boolean;
  open: (k: Knot | null) => void;
  late: RefObject<HTMLElement | null>;
};

/** Owns the WebGL graph scene lifecycle: resize fitting, pointer handoffs, lighting, theme sync, and draw-callback registration. */
export function useGraphScene({ root, canvas, stage, came, graph, held, knot, told, over, setOver, setNamed, onGone, listed, talking, kind, away, open, late }: SceneArgs) {
  const drawn = useRef<Scene | null>(null);
  const places = useRef<Places>(new Map());
  /** The picture, once it holds the rows. */
  const [ready, setReady] = useState<Scene | null>(null);
  const dark = useDark(), which = night.use();
  const latest = useRef({ away, over, held });
  latest.current = { away, over, held };

  useEffect(() => {
    const s = scene(root.current!, canvas.current!, came, {
      drawn: (at) => places.current.forEach((place) => place(at)), gave: onGone, reached: (day) => latest.current.held?.earlier(day),
    });
    // The page is fitted to its room also where nothing can be drawn.
    const sized = new ResizeObserver(() => { const room = fitted(root.current!); s?.resize(room); });
    sized.observe(root.current!);
    if (!s) return (onGone(true), () => sized.disconnect());
    drawn.current = s;
    const off = hand(stage.current!, s, (k, around = []) => { if (!latest.current.away) (setNamed(false), setOver(k), latest.current.held?.say(around.slice(0, AROUND), false)); }, (k) => { if (!latest.current.away) open(k); });
    // The threads to a row that is read go along when its page is scrolled.
    root.current!.addEventListener("scroll", s.ask, true);
    return () => { sized.disconnect(); off(); s.close(); drawn.current = null; };
  }, []);
  useEffect(() => {
    if (graph) drawn.current?.hold(graph);
    else drawn.current?.bare();
    // Nor is one spoken of that may not be seen any more.
    setOver((k) => (k && graph?.of(k.row.id) === k ? k : null));
    setReady(graph ? drawn.current : null);
  }, [graph]);
  useEffect(() => held?.came.subscribe(() => drawn.current?.ask()), [held]);
  useEffect(() => drawn.current?.colour(), [dark, which]);
  useEffect(() => { const room = fitted(root.current!); drawn.current?.resize(room); }, [listed, ready, talking]);
  useEffect(() => drawn.current?.favour(kind && [Number(kind === "item"), Number(kind === "aggregate"), Number(kind === "claim"), Number(kind === "intention")].map((n) => 0.12 + n * 0.88) as [number, number, number, number]), [kind, ready]);

  // Under a hand a row shows all that led to it and all that came of it. One that is read leaves the picture with
  // everything it is tied to, and each goes to its own words. A telling lights its own.
  useEffect(() => {
    if (!ready || !graph || told) return;
    if (knot) {
      setOver(null);
      const links = [...knot.before, ...knot.after];
      return ready.light({ knots: new Map([...links.map((l) => [l.from === knot ? l.to : l.from, 1.7] as const), [knot, 3.2]]), links, veil: 0.07, struck: knot, led: () => pinsIn(root.current!, graph) });
    }
    if (!over) return ready.light(null);
    held!.say([over, ...over.before.map((l) => l.from), ...over.after.map((l) => l.to)]);
    const ways = [wayTo(over, "before", 160), wayTo(over, "after", 90)];
    ready.light({ knots: new Map([...ways.flatMap((w) => w.knots).map((k) => [k, 1.7] as const), [over, 2.8]]), links: ways.flatMap((w) => w.links), veil: 0.24, struck: over });
  }, [over, ready, graph, held, knot, told, knot?.before.length]);

  // A telling leaves the eye close by and the moment drawn back. However it is left, by the page's way back too, all of it shows again.
  const telling = useRef(false);
  useEffect(() => {
    if (telling.current && !told) ready?.all();
    telling.current = !!told;
  }, [told, ready]);

  const far = useCallback((s: Scene) => {
    const near = s.eye.day >= s.whole.day * 1.25 || !s.now;
    root.current?.toggleAttribute("data-near", near);
    root.current?.toggleAttribute("data-far", !near && s.wound < 0.2);
    if (latest.current.over && latest.current.over.t > s.moment) setOver(null);
    if (late.current && document.activeElement === stage.current) late.current.focus({ preventScroll: true });
    if (document.activeElement !== stage.current) late.current = null;
  }, [root, stage, late, setOver]);
  const labels = useCallback((p: Place) => keep(places.current, "labels", p), []);
  const passage = useCallback((p: Place) => keep(places.current, "passage", p), []);
  const hovering = useCallback((p: Place) => keep(places.current, "hover", p), []);
  useEffect(() => keep(places.current, "far", far), [far]);

  return { drawn, ready, labels, passage, hovering };
}

/** Handles keyboard walking and zooming across visible knots on the graph stage. */
export function stepOnStage(e: KeyboardEvent, { graph, ready, knot, told, over, held, setOver, open, clearLate }: {
  graph: Graph | null; ready: Scene | null; knot: Knot | undefined; told: Knot | undefined;
  over: Knot | null; held: Held | undefined; setOver: Dispatch<SetStateAction<Knot | null>>;
  open: (k: Knot | null) => void; clearLate: () => void;
}) {
  if (!graph || !ready || knot || told) return;
  clearLate();
  // Only what is there at the moment shown, and is not stepped back, can be walked to.
  const there = (k: Knot) => k.t <= ready.moment && !k.faint;
  const here = over ?? mattersOf(graph).find(there) ?? graph.knots.findLast(there);
  const beside = (by: 1 | -1) => { const same = graph.knots.filter((k) => k.row.kind === here?.row.kind && there(k)); return same[same.indexOf(here!) + by]; };
  const first = (k: Knot | undefined, way: "before" | "after") => k?.[way].map((l) => (way === "before" ? l.from : l.to)).find(there);
  // The row that was walked to stays where it is.
  const nearer = (by: number) => { const on = over && ready.see(over.t, over.y, over.z); ready.zoom(by, on?.[0], 300, on?.[1]); };
  const step = (k: Knot | undefined) => {
    if (!k) return;
    setOver(k);
    held!.earlier(k.t);
    const [x] = ready.see(k.t, k.y, k.z), { left, right } = ready.room, [width] = ready.size;
    if (x < left + 60 || x > width - right - 60) ready.look(ready.at(k, left + (width - left - right) * 0.6, ready.see(k.t, k.y, k.z)[1], {}), 420);
  };
  const did: Record<string, () => void> = {
    ArrowLeft: () => step(over ? beside(-1) : here), ArrowRight: () => step(over ? beside(1) : here),
    ArrowUp: () => step(over ? first(here, "after") : here), ArrowDown: () => step(over ? first(here, "before") : here),
    Enter: () => { if (over) open(over); }, Escape: () => { setOver(null); ready.all(); }, "+": () => nearer(1.6), "=": () => nearer(1.6), "-": () => nearer(0.62),
  };
  if (did[e.key]) (e.preventDefault(), did[e.key]!());
}
