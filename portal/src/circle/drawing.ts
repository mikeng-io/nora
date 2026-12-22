// One frame of the page's moment on the map: the sun, the people, their routes, what is
// planned, the places and the camera. It moves what React has drawn and draws no words itself.
import type { LngLat, MapPlace } from "../api/proposed";
import type { City } from "../map/city";
import { personRgb } from "../map/gl";
import type { Route } from "../map/routes";
import { isDark } from "../shell/dark";
import { hue } from "../shell/people";
import type { Week } from "./data";
import { knownUntil, lostSince, whereAt, whereNow } from "./signal";
import { advance, instant, spot, startOf, view, type View } from "./moment";
import { legAt, metres, runAt, type Live, type Track } from "./movement";

const TRAIN = 180;
/** How far apart two pictures stand, in pixels. */
const SIDE = 40;
type Box = { x: number; y: number; w: number; h: number };
const meet = (a: Box, b: Box) => Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.y - b.y) < (a.h + b.h) / 2;

export function drawing(root: HTMLElement, city: City, week: () => Week) {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const all = <T,>(kind: string, make: (el: HTMLElement) => T) => [...root.querySelectorAll<HTMLElement>(`[data-${kind}]`)].map(make);
  let following = true;
  let shown: View = view.get();
  let inked = "";
  const born = new Map<string, number>();
  const sides = new Map<string, number>();
  const turns = new Map<string, number>();
  const lifts = new Map<HTMLElement, number>();

  const read = () => ({
    pins: all("person", (el) => ({ el, id: el.dataset.person!, head: el.querySelector<HTMLElement>(".hd")! })),
    places: all("place", (el) => ({ el, name: el.querySelector<HTMLElement>("span")!, place: week().placeOf(el.dataset.place!)!, width: 0 })),
    flags: all("event", (el) => ({ el, body: el.querySelector<HTMLElement>("span")!, stem: el.querySelector<HTMLElement>("u")!, at: week().placeOf(el.dataset.event!)!.at, width: 0 })),
    drop: root.querySelector<HTMLElement>(".drop"),
  });
  let marks = read();
  let missing = false;
  /** React has drawn the marks again. What was just added may only now be there to turn to. */
  function reread() {
    marks = read();
    if (missing && following) compose(false);
  }

  const moving = (ms: number) => week().tracks(view.get().day).some((tr) => (!shown.who || tr.person.id === shown.who) && legAt(tr, ms)?.kind === "trip");
  const spotOf = (tr: Track): LngLat | null => (view.get().live ? whereNow(tr, instant())?.at ?? null : whereAt(tr, instant()));
  const whole = (tr: Track, until: number): LngLat[] => tr.legs.filter((l) => l.from <= until).flatMap((l) => (l.kind === "stay" ? (l.at ? [l.at] : []) : l.line));
  const spots = (ids: string[]): LngLat[] => ids.map((id) => week().placeOf(id)?.at).filter((p): p is LngLat => !!p);

  function everywhere(): LngLat[] {
    const { hidden, day } = view.get();
    const people = hidden.includes("people") ? [] : week().tracks(day).map(spotOf);
    const events = hidden.includes("events") ? [] : spots(week().events.flatMap(({ event }) => event.places));
    const places = hidden.includes("places") ? [] : week().read.places.map((p) => p.at);
    const points = [...people, ...events, ...places].filter((p): p is LngLat => !!p);
    return points.length ? points : week().read.places.map((p) => p.at);
  }

  function compose(jump: boolean) {
    const v = view.get();
    const w = week();
    const at = instant();
    const track = w.tracks(v.day).find((tr) => tr.person.id === v.who);
    const event = w.events.find((c) => c.event.thread === v.event)?.event;
    const there = track && spotOf(track);
    const route = track ? whole(track, Math.min(at, knownUntil(track.person.id))) : [];
    missing = (!!v.event && !event) || (!!v.place && !w.placeOf(v.place));
    if (v.adding || missing) return;
    if (v.look) city.frame(v.look, { closest: 16.2 });
    else if (v.place) city.frame(spots([v.place]), { closest: 16.4, pitch: 60 });
    else if (event) city.frame(spots(event.places).length ? spots(event.places) : everywhere(), { closest: 16, pitch: 58, margin: 96 });
    else if (there && (v.live || v.playing)) city.follow(there, v.live ? 15.7 : 15.2);
    else if (route.length) city.frame(route, { closest: 16 });
    else if (v.day > 0) {
      const planned = spots(w.day(v.day)?.events.flatMap((e) => e.places) ?? []);
      city.frame(planned.length ? planned : everywhere(), { closest: 16, margin: 96 });
    } else city.frame(everywhere(), { closest: 16, margin: Math.max(60, root.clientWidth * 0.085) });
    if (jump) city.tick(16, true);
  }

  function changed() {
    const v = view.get();
    const looks = (["who", "place", "event", "adding", "day", "look", "live", "hidden"] as const).some((k) => v[k] !== shown[k]);
    const moved = looks || (v.playing && !shown.playing);
    shown = v;
    city.setRing(v.place ? week().placeOf(v.place) ?? null : null);
    if (!moved) return;
    // Moving the scrubber keeps the camera where it is; a new choice turns it.
    following = true;
    compose(false);
  }

  function frame(dt: number) {
    advance(dt, moving);
    const v = view.get();
    const at = instant();
    city.repaint(isDark());
    city.setSun(v.day > 0 ? startOf(v.day) + 10 * 3_600_000 : at);

    const tracks = week().tracks(v.day);
    const where = new Map<string, Live | null>();
    for (const tr of tracks) {
      const known = Math.min(at, knownUntil(tr.person.id));
      const spot = v.live ? null : whereAt(tr, at);
      where.set(tr.person.id, v.live ? whereNow(tr, at) : spot && { at: spot, moment: known, run: null, ahead: null, guess: legAt(tr, known)?.by === "train" });
    }

    const chosen = tracks.find((tr) => tr.person.id === v.who);
    const here = chosen && where.get(chosen.person.id);
    const riding = !!here?.guess;
    if (here && following && (v.live || v.playing) && !v.look) city.follow(here.at, riding ? 14.9 : v.live ? 15.7 : 15.2);
    city.setUnder(riding);
    city.tick(dt);
    // The route ends where the picture stands, or where they were last seen.
    ink(v.live && !here ? undefined : chosen, here?.moment ?? Math.min(at, knownUntil(chosen?.person.id ?? "")), here?.run ?? null, v);
    place(where, v, dt);
  }

  /** One person's route, up to the moment shown and never for everyone at once. */
  function ink(track: Track | undefined, at: number, run: number | null, v: View) {
    const routes: Route[] = [];
    const now = performance.now();
    const newest = track ? track.legs.findLastIndex((l) => l.kind === "trip" && l.from <= at) : -1;
    track?.legs.forEach((l, i) => {
      if (l.kind === "stay" || l.from > at) return;
      const key = `${v.day}/${track.person.id}/${i}`;
      const until = l.to <= at ? l.run.at(-1)! : run ?? runAt(l, at);
      if (!born.has(key)) born.set(key, now);
      const fade = reduce ? 1 : Math.min(1, (now - born.get(key)!) / 240);
      const opacity = fade * (l.to > at || i === newest ? 1 : 0.4);
      const base = { line: l.line, run: l.run, colour: personRgb(hue(track.person.id), isDark()), since: 0, until, opacity };
      routes.push({ ...base, key, dotted: l.by === "train", width: l.by === "train" ? 4 : 3 });
      if (l.by === "train" && l.to > at) routes.push({ ...base, key: `${key}/train`, dotted: false, width: 12, until: Math.max(TRAIN, until), since: Math.max(0, until - TRAIN), opacity: fade });
    });
    for (const key of born.keys()) if (!routes.some((r) => r.key === key)) born.delete(key);
    const sign = routes.map((r) => `${r.key}:${Math.round(r.until)}:${r.opacity.toFixed(2)}:${r.colour[0]}`).join();
    if (sign === inked) return;
    inked = sign;
    city.setRoutes(routes);
  }

  /** People who would cover each other stand side by side, each on the side they are really on. */
  function beside(id: string, at: Map<string, [number, number]>): number {
    const [x, y] = at.get(id)!;
    const near = [...at].filter(([, [ox, oy]]) => Math.hypot(ox - x, oy - y) < SIDE).sort(([a, p], [b, r]) => p[0] - r[0] || (a < b ? -1 : 1));
    const middle = near.reduce((sum, [, p]) => sum + p[0], 0) / near.length;
    return middle + (near.findIndex(([o]) => o === id) - (near.length - 1) / 2) * SIDE - x;
  }

  /** Pictures and names keep their size and are only moved. */
  function place(where: Map<string, Live | null>, v: View, dt: number) {
    const glide = reduce ? 1 : 1 - Math.exp(-dt / 110);
    const edge = root.clientWidth;
    /** How far words of this width move to stay on the map while what they name is on it. */
    const inward = (x: number, w: number) => (x < 0 || x > edge ? 0 : Math.max(0, w / 2 + 6 - x) + Math.min(0, edge - x - w / 2 - 6));
    const at = new Map([...where].flatMap(([id, s]) => (s ? [[id, city.project(s.at)] as const] : [])));
    const seen = marks.pins.filter((pin) => at.has(pin.id));
    for (const pin of marks.pins) {
      const xy = at.get(pin.id);
      pin.el.classList.toggle("off-map", !xy);
      if (!xy) continue;
      const want = beside(pin.id, at);
      const side = sides.get(pin.id) ?? want;
      sides.set(pin.id, side + (want - side) * glide);
      pin.el.style.transform = `translate(${xy[0] + sides.get(pin.id)!}px,${xy[1]}px)`;
      const s = where.get(pin.id)!;
      pin.el.classList.toggle("dim", (!!v.who && v.who !== pin.id) || !!v.event || !!v.adding);
      pin.el.classList.toggle("est", s.guess);
      pin.el.classList.toggle("quiet", v.live && lostSince(pin.id) !== null);
      pin.el.classList.toggle("going", !!s.ahead);
      if (s.ahead) {
        const to = city.project(s.ahead);
        const turn = Math.atan2(to[1] - xy[1], to[0] - xy[0]);
        const was = turns.get(pin.id) ?? turn;
        turns.set(pin.id, was + Math.atan2(Math.sin(turn - was), Math.cos(turn - was)) * glide);
        pin.head.style.transform = `rotate(${turns.get(pin.id)}rad) translateX(30px)`;
      }
    }

    // A flag stands on its spot, clear of every picture; where two would cover each other, the farther one stands taller.
    const flags = marks.flags.map((f) => ({ ...f, xy: city.project(f.at), f })).sort((a, b) => b.xy[1] - a.xy[1]);
    const faces = seen.map(({ id }) => ({ x: at.get(id)![0] + sides.get(id)!, y: at.get(id)![1], w: 46, h: 46 }));
    const up: Box[] = [...faces];
    for (const { xy, f } of flags) {
      f.width = f.body.offsetWidth;
      const shift = inward(xy[0], f.width);
      let rise = 34;
      const box = () => ({ x: xy[0] + shift, y: xy[1] - rise - 14, w: f.width + 6, h: 32 });
      while (rise < 240 && up.some((b) => meet(b, box()))) rise += 6;
      up.push(box());
      const lift = lifts.get(f.el) ?? rise;
      lifts.set(f.el, lift + (rise - lift) * glide);
      f.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      f.body.style.transform = `translate(calc(-50% + ${shift}px),${-lifts.get(f.el)! - 28}px)`;
      f.stem.style.height = `${lifts.get(f.el)! - (v.hidden.includes("places") ? 0 : 13)}px`;
      f.el.style.zIndex = String(2 + Math.round(xy[1] / 10));
      f.el.classList.toggle("dim", (!!v.event && f.el.ariaPressed !== "true") || !!v.adding || !!v.who);
    }

    // Where places crowd, the one looked at stays, then those with a flag, then homes; the rest wait for a closer look.
    const flagged = new Set(marks.flags.map((f) => f.el.dataset.event));
    const rank = ({ id, kind }: MapPlace) => (id === v.place ? 0 : flagged.has(id) ? 1 : kind === "home" ? 2 : 3);
    const icons: { l: (typeof marks.places)[number]; xy: [number, number] }[] = [];
    for (const l of [...marks.places].sort((a, b) => rank(a.place) - rank(b.place))) {
      const xy = city.project(l.place.at);
      const crowded = rank(l.place) > 1 && icons.some((o) => Math.hypot(o.xy[0] - xy[0], o.xy[1] - xy[1]) < 22);
      l.el.classList.toggle("off-map", crowded);
      if (!crowded) icons.push({ l, xy });
    }
    const taken: Box[] = [...up];
    for (const { l, xy } of icons) {
      l.width ||= l.name.offsetWidth;
      const shift = inward(xy[0], l.width);
      const covered = faces.some((f) => Math.hypot(f.x - xy[0], f.y - xy[1]) < 30);
      const name = { x: xy[0] + shift, y: xy[1] + (covered ? 44 : 34), w: l.width + 6, h: 22 };
      const clash = l.place.id !== v.place && (taken.some((b) => meet(b, name)) || icons.some((o) => o.l !== l && meet({ x: o.xy[0], y: o.xy[1], w: 24, h: 24 }, name)));
      if (!clash) taken.push(name);
      l.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      l.name.style.marginLeft = `${shift}px`;
      l.el.classList.toggle("under", covered);
      l.el.classList.toggle("mute", clash);
    }

    if (marks.drop) {
      const mid = city.middle();
      const xy = city.project(mid);
      marks.drop.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      const was = spot.get();
      if (!was || metres(was, mid) > 1) spot.set(mid);
    }
  }

  city.onPress((at) => view.get().adding && city.follow(at));

  return {
    frame, compose, changed, reread,
    /** A hand on the map: the camera stays where they put it. */
    letGo() { following = false; },
    resized() { if (following) compose(false); },
  };
}
