// One frame of the page's moment on the map: the sun, the people, their routes, what is
// planned, the places and the camera. It moves what React has drawn and draws no words itself.
import { demo } from "../api/demo";
import type { LngLat } from "../api/proposed";
import type { City } from "../map/city";
import { personRgb } from "../map/gl";
import type { Route } from "../map/routes";
import { isDark } from "../shell/dark";
import { hue } from "../shell/people";
import { lostSince, type Week } from "./data";
import { advance, instant, spot, startOf, view, type View } from "./moment";
import { FIX, legAt, liveAt, metres, placeAt, runAt, type Live, type Track } from "./movement";

const TRAIN = 180;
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
    places: all("place", (el) => ({ el, place: week().placeOf(el.dataset.place!)!, width: 0 })),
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
  const whole = (tr: Track, until: number): LngLat[] => tr.legs.filter((l) => l.from <= until).flatMap((l) => (l.kind === "stay" ? (l.at ? [l.at] : []) : l.line));
  const spots = (ids: string[]): LngLat[] => ids.map((id) => week().placeOf(id)?.at).filter((p): p is LngLat => !!p);

  function everywhere(): LngLat[] {
    const { hidden, day } = view.get();
    const people = hidden.includes("people") ? [] : week().tracks(day).map((tr) => placeAt(tr, instant()));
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
    missing = (!!v.event && !event) || (!!v.place && !w.placeOf(v.place));
    if (v.adding || missing) return;
    if (v.look) city.frame(v.look, { closest: 16.2 });
    else if (v.place) city.frame(spots([v.place]), { closest: 16.4, pitch: 60 });
    else if (event) city.frame(spots(event.places), { closest: 16, pitch: 58, margin: 96 });
    else if (track && (v.live || v.playing)) city.follow(placeAt(track, at) ?? w.read.places[0]!.at, v.live ? 15.7 : 15.2);
    else if (track) city.frame(whole(track, at), { closest: 16 });
    else if (v.day > 0) {
      const there = spots(w.day(v.day)?.events.flatMap((e) => e.places) ?? []);
      city.frame(there.length ? there : everywhere(), { closest: 16, margin: 96 });
    } else city.frame(everywhere(), { closest: 16, margin: 60 });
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
    const down = demo.locationDown.get() && v.live;
    const people = v.day <= 0 && !down;
    city.repaint(isDark());
    city.setSun(v.day > 0 ? startOf(v.day) + 10 * 3_600_000 : at);

    const tracks = week().tracks(v.day);
    const where = new Map<string, Live | null>();
    for (const tr of tracks) {
      const l = v.live ? liveAt(tr, at, lostSince(tr.person.id)) : null;
      const p = v.live ? l?.at : placeAt(tr, at);
      where.set(tr.person.id, people && p ? { at: p, ahead: v.live ? l!.ahead : null, guess: legAt(tr, at)?.by === "train" } : null);
    }

    const chosen = tracks.find((tr) => tr.person.id === v.who);
    const here = chosen && where.get(chosen.person.id);
    const riding = !!here && legAt(chosen!, at)?.by === "train";
    if (here && following && (v.live || v.playing) && !v.look) city.follow(here.at, riding ? 14.9 : v.live ? 15.7 : 15.2);
    city.setUnder(riding);
    city.tick(dt);
    ink(chosen && people ? chosen : undefined, at, v);
    place(where, v, dt);
  }

  /** One person's route, up to the moment shown and never for everyone at once. */
  function ink(track: Track | undefined, at: number, v: View) {
    const routes: Route[] = [];
    const now = performance.now();
    const newest = track ? track.legs.findLastIndex((l) => l.kind === "trip" && l.from <= at) : -1;
    track?.legs.forEach((l, i) => {
      if (l.kind === "stay" || l.from > at) return;
      const key = `${v.day}/${track.person.id}/${i}`;
      const lost = v.live ? lostSince(track.person.id) : null;
      const until = l.to <= at ? l.run.at(-1)! : runAt(l, Math.max(l.from, lost !== null ? Math.floor(lost / FIX) * FIX : v.live && l.by !== "train" ? at - FIX : at));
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

  /** Pictures and names keep their size and are only moved. */
  function place(where: Map<string, Live | null>, v: View, dt: number) {
    const glide = reduce ? 1 : 1 - Math.exp(-dt / 110);
    const at = new Map([...where].flatMap(([id, s]) => (s ? [[id, city.project(s.at)] as const] : [])));
    const seen = marks.pins.filter((pin) => at.has(pin.id));
    for (const pin of marks.pins) {
      const xy = at.get(pin.id);
      pin.el.classList.toggle("off-map", !xy);
      if (!xy) continue;
      const near = seen.map((p) => p.id).filter((id) => Math.hypot(at.get(id)![0] - xy[0], at.get(id)![1] - xy[1]) < 26);
      const side = sides.get(pin.id) ?? 0;
      sides.set(pin.id, side + ((near.indexOf(pin.id) - (near.length - 1) / 2) * 30 - side) * glide);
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

    // A flag stands on its spot; where two would cover each other, the farther one stands taller.
    const flags = marks.flags.map((f) => ({ ...f, xy: city.project(f.at), f })).sort((a, b) => b.xy[1] - a.xy[1]);
    const up: Box[] = [];
    for (const { xy, f } of flags) {
      f.width = f.body.offsetWidth;
      let rise = 34;
      const box = () => ({ x: xy[0], y: xy[1] - rise - 14, w: f.width + 6, h: 32 });
      while (rise < 240 && up.some((b) => meet(b, box()))) rise += 6;
      up.push(box());
      const lift = lifts.get(f.el) ?? rise;
      lifts.set(f.el, lift + (rise - lift) * glide);
      f.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      f.body.style.transform = `translate(-50%,${-lifts.get(f.el)! - 28}px)`;
      f.stem.style.height = `${lifts.get(f.el)! - (v.hidden.includes("places") ? 0 : 13)}px`;
      f.el.style.zIndex = String(2 + Math.round(xy[1] / 10));
      f.el.classList.toggle("dim", (!!v.event && f.el.ariaPressed !== "true") || !!v.adding || !!v.who);
    }

    const icons = marks.places.map((l) => ({ l, xy: city.project(l.place.at) }));
    const taken: Box[] = [...up];
    for (const { l, xy } of icons) {
      l.width ||= l.el.querySelector("span")!.offsetWidth;
      const covered = seen.some(({ id }) => Math.hypot(at.get(id)![0] - xy[0], at.get(id)![1] - xy[1]) < 30);
      const name = { x: xy[0], y: xy[1] + 34, w: l.width + 6, h: 22 };
      const clash = l.place.id !== v.place && (taken.some((b) => meet(b, name)) || icons.some((o) => o.l !== l && meet({ x: o.xy[0], y: o.xy[1], w: 24, h: 24 }, name)));
      if (!clash) taken.push(name);
      l.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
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
