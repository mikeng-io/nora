// One frame of the page's moment on the map: the sun, the people, their routes, what is
// planned, the places and the camera. It moves what React has drawn and draws no words itself.
import type { LngLat, MapPlace } from "../api/proposed";
import type { City } from "../map/city";
import { hex, personRgb } from "../map/gl";
import type { Route } from "../map/routes";
import { isDark } from "../shell/dark";
import { hue } from "../shell/people";
import { session } from "../shell/session";
import type { Event } from "../threads/event";
import { bunches, bunchesAt } from "./bunch";
import { arrange, meet, mostOf, sideBySide, type Box, type Card } from "./cards";
import type { Week } from "./data";
import { ground } from "./ground";
import { here as standing, whichPlace } from "./here";
import { knownUntil, lostSince, whereAt, whereNow } from "./signal";
import { aimed, atTime, instant, spot, view, type View } from "./moment";
import { metres, runAt, type Live, type Track } from "./movement";

/** How far apart two pictures stand, in pixels: people who happen to be near each other, and people who are together. */
const SIDE = 46;
const LAP = 28;
/** From here on down there are streets and buildings to be seen, not only the lie of the land. */
const NEAR = 13.2;
/** How near everybody together is looked at: at one place, more is to be seen than that place. */
const OVERVIEW = 15;
/** How far a picture at the edge of the map keeps from it, so that its arrow stays whole. */
const INSET = { x: 38, top: 36, bottom: 38 };
/** How much of a picture may be covered before it stands at the edge. */
const HALF = 14;
/** Where somebody out of view is drawn, and which way they are from there. */
type Edge = { xy: [number, number]; turn: number };
/** From one dash of a guessed ride to the next, in metres. */
const DASH = 160;
/** How far eyes turn, in the hundredths a face is drawn in. */
const GAZE = 7;
/** Half as tall as the light under those at a place, as a ring of people together, and as a face. */
const DISC = 39, RING = 28, FACE = 23;

const middle = (all: number[]) => all.reduce((sum, n) => sum + n, 0) / all.length;

export function drawing(root: HTMLElement, city: City, week: () => Week) {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const all = <T,>(kind: string, make: (el: HTMLElement) => T) => [...root.querySelectorAll<HTMLElement>(`[data-${kind}]`)].map(make);
  let following = true;
  let shown: View = view.get();
  let inked = "";
  const born = new Map<string, number>();
  const sides = new Map<string, [number, number]>();
  const turns = new Map<string, number>();
  const drawnAt = new Map<string, [number, number]>();
  const lifts = new Map<HTMLElement, number>();
  /** What each picture stands by: its own spot, the edge of the map, or the mark of a place. */
  const by = new Map<string, string>();

  const read = () => ({
    pins: all("person", (el) => ({ el, id: el.dataset.person!, head: el.querySelector<HTMLElement>(".hd")!, name: el.querySelector<HTMLElement>("b")!, width: 0, height: 0, said: "" })),
    bonds: all("bond", (el) => ({ el, ids: el.dataset.bond!.split(","), name: el.querySelector<HTMLElement>("b")!, width: 0, height: 0, said: "" })),
    places: all("place", (el) => ({ el, name: el.querySelector<HTMLElement>("span")!, place: week().placeOf(el.dataset.place!)!, width: 0, height: 0, said: "" })),
    flags: all("event", (el) => ({ el, body: el.querySelector<HTMLElement>("span")!, stem: el.querySelector<HTMLElement>("u")!, at: JSON.parse(el.dataset.at!) as LngLat, width: 0 })),
    drop: root.querySelector<HTMLElement>(".drop"),
  });
  /** What a mark says may change by the minute, and is only measured then. */
  function measured<M extends { name: HTMLElement; said: string; width: number; height: number }>(mark: M): M {
    const now = mark.name.textContent!;
    if (now !== mark.said) [mark.said, mark.width, mark.height] = [now, mark.name.offsetWidth, mark.name.offsetHeight];
    return mark;
  }
  let marks = read();
  /** What the camera should turn to is still being read. */
  let missing = false;
  /** React has drawn the marks again. What to turn to may only now be there; the first of it is shown at once, for until then there was only the city. */
  function reread() {
    marks = read();
    if (missing && following) compose(!shownAny);
  }
  let shownAny = false;
  /** Who is looked at, as long as they are among those shown. A link to somebody who is not dims nobody else. */
  const chosenIn = (tracks: Track[], v: View) => tracks.find((tr) => tr.person.id === v.who);

  const spotOf = (tr: Track): LngLat | null => (view.get().live ? whereNow(tr, instant())?.at ?? null : whereAt(tr, instant()));
  const whole = (tr: Track, until: number): LngLat[] => tr.legs.filter((l) => l.from <= until).flatMap((l) => (l.kind === "stay" ? (l.at ? [l.at] : []) : l.ways.flatMap((w) => w.line)));
  const spots = (ids: string[]): LngLat[] => ids.map((id) => week().placeOf(id)?.at).filter((p): p is LngLat => !!p);

  const planned = (event: Pick<Event, "places">) => week().spotsOf(event).map((s) => s.at);

  const placesKept = () => (view.get().hidden.includes("places") ? [] : week().read.places.map((p) => p.at));
  /**
   * Now: the people, or where nobody can be placed the places kept. A day gone by: all of where it went, so
   * that it can be played without the camera running after it.
   */
  function everywhere(everyone: boolean): LngLat[] {
    const { hidden, day, live } = view.get();
    const tracks = hidden.includes("people") ? [] : week().tracks(day);
    if (!live) { const went = tracks.flatMap((tr) => whole(tr, knownUntil(tr.person.id))); return went.length ? went : placesKept(); }
    const placed = tracks.flatMap((tr) => { const at = spotOf(tr); return at ? [{ id: tr.person.id, at }] : []; });
    // A few who are far off are left to the edge of the map, the viewer last, where the rest can be seen from nearer then.
    const here = everyone ? placed : mostOf(placed, NEAR, (some) => city.zoomOver(some.map((p) => p.at)), (some) => {
      const mid = [0, 1].map((k) => middle(some.map((p) => p.at[k]!))) as LngLat;
      const off = (p: (typeof placed)[number]) => metres(p.at, mid) - (p.id === session.get().person ? 1 : 0);
      return some.reduce((a, b) => (off(b) > off(a) ? b : a));
    });
    return here.length ? here.map((p) => p.at) : placesKept();
  }

  function compose(jump: boolean, everyone = false) {
    const v = view.get();
    const w = week();
    const at = instant();
    const track = chosenIn(w.tracks(v.day), v);
    const event = w.events.find((c) => c.event.thread === v.event)?.event;
    const there = track && spotOf(track);
    const route = track ? whole(track, Math.min(at, knownUntil(track.person.id))) : [];
    missing = (!!v.event && !event && w.coming === "waits") || (!!event && w.places === "waits" && event.places.some((p) => p.id)) || (!!v.place && !w.placeOf(v.place) && w.places === "waits") || (v.day < 0 && w.day(v.day).part === "waits");
    if (v.adding || missing) return;
    const all = everywhere(everyone);
    missing = !all.length;
    if (v.look) city.frame(v.look, { closest: 16.2 });
    else if (v.place && w.placeOf(v.place)) city.frame(spots([v.place]), { closest: 16.4, pitch: 60 });
    else if (event) city.frame(planned(event).length ? planned(event) : all, { closest: 16, pitch: 58 });
    else if (there && (v.live || v.playing)) city.follow(there, v.live ? 15.7 : 15.2);
    else if (route.length) city.frame(route, { closest: 16 });
    else if (v.day > 0) {
      const theDay = w.events.filter((c) => c.day === v.day).flatMap((c) => planned(c.event));
      city.frame(theDay.length ? theDay : all, { closest: 16 });
    } else city.frame(all, { closest: v.live ? OVERVIEW : 16 });
    shownAny ||= all.length > 0;
    if (jump) city.tick(16, true);
  }

  /** The ground of the place looked at, and of each that somebody is at. */
  function rings() {
    const { place } = view.get(), lit = [...standing.get().keys()];
    city.setRings([...new Set([...(place ? [place] : []), ...lit])].flatMap((id) => { const p = week().placeOf(id); return p ? [{ at: p.at, radius_m: p.radius_m ?? null, lit: lit.includes(id) }] : []; }));
  }

  function changed() {
    const v = view.get();
    const was = shown;
    const looks = (["who", "place", "event", "adding", "day", "look", "live", "hidden"] as const).some((k) => v[k] !== shown[k]);
    const moved = looks || (v.playing && !shown.playing);
    shown = v;
    rings();
    if (!moved) return;
    if (v.adding && !was.adding) city.near();
    // Moving the scrubber keeps the camera where it is; a new choice turns it.
    following = true;
    compose(false);
  }

  function frame(dt: number) {
    const v = view.get();
    const at = instant();
    city.repaint(isDark());
    city.setGround(ground.get());
    root.toggleAttribute("data-outside", city.outside);
    city.setSun(v.day > 0 ? atTime(v.day, 10 * 60) : at);

    const tracks = week().tracks(v.day);
    const where = new Map<string, Live | null>();
    for (const tr of tracks) {
      const known = Math.min(at, knownUntil(tr.person.id));
      const spot = v.live ? null : whereAt(tr, at);
      where.set(tr.person.id, v.live ? whereNow(tr, at) : spot && { at: spot, moment: known, ahead: null });
    }

    const chosen = chosenIn(tracks, v);
    const here = chosen && where.get(chosen.person.id);
    if (here && following && (v.live || v.playing) && !v.look) city.follow(here.at, v.live ? 15.7 : 15.2);
    city.tick(dt);
    // The route ends where the picture stands, or where they were last seen.
    ink(v.live && !here ? undefined : chosen, here?.moment ?? Math.min(at, knownUntil(chosen?.person.id ?? "")));
    place(where, { ...v, who: chosenIn(week().tracks(0), v)?.person.id ?? null, event: week().events.some((c) => c.event.thread === v.event) ? v.event : null }, dt);
  }

  /** One person's route, up to the moment shown and never for everyone at once. */
  function ink(track: Track | undefined, at: number) {
    const routes: Route[] = [];
    const now = performance.now();
    const newest = track ? track.legs.findLastIndex((l) => l.kind === "trip" && l.from <= at) : -1;
    // Between two ways of a trip nobody saw them. Nothing is drawn there but a ride that Nora guessed, dashed, once they were seen again.
    track?.legs.forEach((l, i) => l.guessed?.forEach((g, n) => {
      if (g.to <= at) routes.push({ key: `${track.person.id}/${g.from}/guess${n}/${g.line.length}`, line: g.line, run: g.run, colour: hex(g.colour), width: 3, until: Infinity, opacity: i === newest ? 1 : 0.4, dash: DASH });
    }));
    track?.legs.forEach((l, i) => l.ways.forEach((w) => {
      if (w.at[0]! > at || w.line.length < 2) return;
      // A trip that is worked out anew may be another line.
      const key = `${track.person.id}/${w.at[0]}/${w.line.length}`;
      if (!born.has(key)) born.set(key, now);
      const fade = reduce ? 1 : Math.min(1, (now - born.get(key)!) / 240);
      routes.push({ key, line: w.line, run: w.run, colour: personRgb(hue(track.person.id), isDark()), width: 3, until: runAt(w, at), opacity: fade * (i === newest ? 1 : 0.4) });
    }));
    for (const key of born.keys()) if (!routes.some((r) => r.key === key)) born.delete(key);
    const sign = routes.map((r) => `${r.key}:${Math.round(r.until)}:${r.opacity.toFixed(2)}:${r.colour[0]}`).join();
    if (sign === inked) return;
    inked = sign;
    city.setRoutes(routes);
  }

  /**
   * How far each picture is moved from its spot. Those together close up around the middle of them; whoever
   * else would cover somebody stands side by side with them, each on the side they are really on.
   */
  function shifts(at: Map<string, [number, number]>, houses: string[][], together: string[][]): Map<string, [number, number]> {
    const mean = (ids: string[], k: 0 | 1) => ids.reduce((sum, id) => sum + at.get(id)![k], 0) / ids.length;
    const all = [...houses, ...together], units = [...all, ...[...at.keys()].filter((id) => !all.flat().includes(id)).map((id) => [id])]
      .map((ids) => ({ ids, x: mean(ids, 0), y: mean(ids, 1), w: SIDE + (ids.length - 1) * LAP + (houses.includes(ids) ? 2 * DISC - SIDE : 0) }));
    return new Map(sideBySide(units, SIDE, city.free).flatMap(({ ids, x, y }) => ids.map((id, i): [string, [number, number]] => [id, [x + (i - (ids.length - 1) / 2) * LAP - at.get(id)![0], y - at.get(id)![1]]])));
  }

  /** Whoever is out of view, and which way they are from the middle of what is free. */
  function outside(where: Map<string, Live | null>, at: Map<string, [number, number]>): Map<string, [number, number]> {
    const { left, top, right, bottom } = city.free, [cx, cy] = [(left + right) / 2, (top + bottom) / 2];
    return new Map([...at].flatMap(([id, [x, y]]) => {
      const away = city.toward(where.get(id)!.at);
      if (away !== null) return [[id, [Math.cos(away), Math.sin(away)] as [number, number]] as const];
      return x > left + HALF && x < right - HALF && y > top + HALF && y < bottom - HALF ? [] : [[id, [x - cx, y - cy] as [number, number]] as const];
    }));
  }

  /** Each of them at the edge on the side they are on, clear of the others and of those `inside`. */
  function edges(out: Map<string, [number, number]>, inside: [number, number][]): Map<string, Edge> {
    const { left, top, right, bottom } = city.free, all = new Map<string, Edge>();
    const [cx, cy] = [(left + right) / 2, (top + bottom) / 2];
    const [rx, over, under] = [cx - left - INSET.x, cy - top - INSET.top, bottom - cy - INSET.bottom];
    for (const [id, [dx, dy]] of out) {
      const [side, end] = [Math.abs(dx) / rx, dy < 0 ? -dy / over : dy / under], far = Math.max(side, end);
      const spot: [number, number] = [cx + dx / far, cy + dy / far];
      const taken = [...inside, ...[...all.values()].map((e) => e.xy)];
      const [sx, sy] = side >= end ? [0, spot[1] > cy ? -6 : 6] : [spot[0] > cx ? -6 : 6, 0];
      for (let step = 0; step < 60 && taken.some((p) => Math.abs(p[0] - spot[0]) < SIDE && Math.abs(p[1] - spot[1]) < SIDE); step++) { spot[0] += sx; spot[1] += sy; }
      all.set(id, { xy: spot, turn: Math.atan2(dy, dx) });
    }
    return all;
  }

  /** Pictures and names keep their size and are only moved. */
  function place(where: Map<string, Live | null>, v: View, dt: number) {
    const glide = reduce ? 1 : 1 - Math.exp(-dt / 110);
    // A replay is quick, and now goes at the pace of life: they make room and turn as gently.
    const gently = reduce ? 1 : v.live ? 1 - Math.exp(-dt / 320) : glide;
    const { free } = city, hidden = (x: number) => x < free.left || x > free.right;
    /** How far words of this width move to stay in what is free of the map while what they name is in it. */
    const inward = (x: number, w: number) => (hidden(x) ? 0 : Math.max(0, free.left + w / 2 + 6 - x) + Math.min(0, free.right - x - w / 2 - 6));
    const at = new Map([...where].flatMap(([id, s]) => (s ? [[id, city.project(s.at)] as const] : [])));
    const roomy = free.right - free.left > 2 * INSET.x && free.bottom - free.top > INSET.top + INSET.bottom;
    const out = !roomy || v.who || v.place || v.event || v.adding ? new Map<string, [number, number]>() : outside(where, at);
    // Whoever is at a place stands on its mark. On their way to it they are not there yet.
    const marked = new Map(marks.places.map((l) => [l.place.id, l.place]));
    const houses = new Map<string, string[]>();
    for (const tr of week().tracks(v.day)) {
      const id = tr.person.id, s = where.get(id);
      const house = s && !s.ahead && !out.has(id) ? marked.get(whichPlace(week(), tr, { ms: instant(), day: v.day, live: v.live }) ?? "") : undefined;
      if (!house) continue;
      at.set(id, city.project(house.at));
      houses.set(house.id, [...(houses.get(house.id) ?? []), id]);
    }
    const said = (all: ReadonlyMap<string, readonly string[]>) => [...all].map(([place, ids]) => `${place}:${ids.join()}`).join("/");
    if (said(houses) !== said(standing.get())) { standing.set(houses); rings(); }
    const housed = new Map([...houses].flatMap(([place, ids]) => ids.map((id) => [id, place] as const)));
    const seen = marks.pins.filter((pin) => at.has(pin.id));
    const together = bunchesAt(week().day(v.day), where, (id) => v.live && lostSince(id) !== null).map((ids) => ids.filter((id) => seen.some((pin) => pin.id === id))).filter((ids) => ids.length > 1);
    const here = together.filter((ids) => ids.every((id) => !out.has(id) && !housed.has(id)));
    if (here.join("/") !== bunches.get().join("/")) bunches.set(here);
    const wanted = shifts(new Map([...at].filter(([id]) => !out.has(id))), [...houses.values()], here);
    const aside = edges(out, [...wanted].map(([id, [x, y]]) => [at.get(id)![0] + x, at.get(id)![1] + y]));
    for (const [id, edge] of aside) at.set(id, edge.xy);
    for (const pin of marks.pins) {
      const xy = at.get(pin.id);
      pin.el.classList.toggle("off-map", !xy);
      if (!xy) continue;
      const want = wanted.get(pin.id) ?? [0, 0], edge = aside.get(pin.id);
      // Who comes to the edge or to a place, or back from it, glides there from where they were drawn.
      const spot = edge ? "edge" : housed.get(pin.id) ?? "";
      if ((by.get(pin.id) ?? spot) !== spot && drawnAt.has(pin.id)) sides.set(pin.id, [drawnAt.get(pin.id)![0] - xy[0], drawnAt.get(pin.id)![1] - xy[1]]);
      by.set(pin.id, spot);
      const was = sides.get(pin.id) ?? want;
      const side: [number, number] = [was[0] + (want[0] - was[0]) * gently, was[1] + (want[1] - was[1]) * gently];
      sides.set(pin.id, side);
      drawnAt.set(pin.id, [xy[0] + side[0], xy[1] + side[1]]);
      pin.el.style.transform = `translate(${xy[0] + side[0]}px,${xy[1] + side[1]}px)`;
      const s = where.get(pin.id)!;
      const house = houses.get(housed.get(pin.id) ?? ""), bunch = house && house.length > 1 ? house : here.find((ids) => ids.includes(pin.id));
      pin.el.classList.toggle("with", !!bunch || !!house);
      pin.el.classList.toggle("housed", !!house);
      pin.el.classList.toggle("dim", (!!v.who && v.who !== pin.id) || !!v.event || !!v.adding);
      pin.el.classList.toggle("quiet", v.live && lostSince(pin.id) !== null);
      pin.el.classList.toggle("aside", !!edge);
      pin.el.classList.toggle("going", !!s.ahead && !bunch);
      // They look where they are going, and those together look at each other.
      let gaze = bunch ? Math.sign((bunch.length - 1) / 2 - bunch.indexOf(pin.id)) : 0;
      let down = 0;
      if (s.ahead || edge) {
        const to = s.ahead ? city.project(s.ahead) : xy;
        const turn = edge?.turn ?? Math.atan2(to[1] - xy[1], to[0] - xy[0]);
        const from = turns.get(pin.id) ?? turn;
        turns.set(pin.id, from + Math.atan2(Math.sin(turn - from), Math.cos(turn - from)) * gently);
        pin.head.style.transform = `rotate(${turns.get(pin.id)}rad) translateX(32px)`;
        if (!bunch) [gaze, down] = [Math.cos(turns.get(pin.id)!), Math.sin(turns.get(pin.id)!)];
      }
      pin.el.style.setProperty("--gx", `${(gaze * GAZE).toFixed(1)}px`);
      pin.el.style.setProperty("--gy", `${(down * GAZE * 0.6).toFixed(1)}px`);
    }

    const rows: { x: number; y: number }[] = [];
    for (const bond of marks.bonds) {
      const [first, last] = [bond.ids[0]!, bond.ids.at(-1)!].map((id) => at.get(id) && sides.get(id) && [at.get(id)![0] + sides.get(id)![0], at.get(id)![1] + sides.get(id)![1]]);
      bond.el.classList.toggle("off-map", !first || !last);
      rows.push(first && last ? { x: (first[0]! + last[0]!) / 2, y: (first[1]! + last[1]!) / 2 } : { x: NaN, y: NaN });
      if (!first || !last) continue;
      bond.el.style.transform = `translate(${(first[0]! + last[0]!) / 2}px,${(first[1]! + last[1]!) / 2}px)`;
      bond.el.style.setProperty("--wide", `${Math.abs(last[0]! - first[0]!)}px`);
      bond.el.classList.toggle("dim", (!!v.who && !bond.ids.includes(v.who)) || !!v.event || !!v.adding);
    }

    const faceOf = new Map(seen.map((pin): [string, Box] => {
      const [x, y] = drawnAt.get(pin.id)!, wide = aside.has(pin.id) ? 2 * INSET.x - 20 : 2 * FACE;
      return [pin.id, { x, y, w: wide, h: housed.has(pin.id) ? 60 : wide }];
    })), faces = [...faceOf.values()];
    /** Where a place's mark is drawn: under those who are at it, or on its spot. */
    const base = (l: (typeof marks.places)[number]): [number, number] => {
      const ids = houses.get(l.place.id)?.filter((id) => drawnAt.has(id));
      return ids?.length ? [0, 1].map((k) => ids.reduce((sum, id) => sum + drawnAt.get(id)![k]!, 0) / ids.length) as [number, number] : city.project(l.place.at);
    };
    // What is looked at has the first choice, then the places with most people at them.
    const words = [
      ...marks.places.filter((l) => houses.has(l.place.id)).map((l) => { const [x, y] = base(l), ids = houses.get(l.place.id)!; return { mark: l, x, y, gap: DISC, ids, sure: v.place === l.place.id || (!!v.who && ids.includes(v.who)), rank: ids.length + 2 }; }),
      ...marks.bonds.map((mark, i) => ({ mark, ...rows[i]!, gap: RING, ids: mark.ids, sure: !!v.who && mark.ids.includes(v.who), rank: 2 })),
      ...seen.filter((pin) => !aside.has(pin.id) && !pin.el.classList.contains("with")).map((mark) => { const [x, y] = drawnAt.get(mark.id)!; return { mark, x, y, gap: FACE, ids: [mark.id], sure: v.who === mark.id, rank: 1 }; }),
    ].filter(({ x }) => !Number.isNaN(x)).sort((a, b) => Number(b.sure) - Number(a.sure) || b.rank - a.rank);
    const cards = words.map(({ mark, x, y, gap, ids, sure }): Card => { const { width: w, height: h, el } = measured(mark); return { x, y, w, h, gap, own: ids.flatMap((id) => faceOf.get(id) ?? []), sure, was: !el.classList.contains("mute") }; });
    const shown = arrange(cards, faces, free);
    shown.forEach((to, i) => {
      const { mark: { el }, gap } = words[i]!;
      el.classList.toggle("mute", !to);
      el.style.setProperty("--sx", `${to?.shift ?? 0}px`);
      el.style.setProperty("--sy", `${to?.over ? -2 * gap - cards[i]!.h : 0}px`);
    });

    // A flag stands on its spot, clear of every picture; where two would cover each other, the farther one stands taller.
    const flags = marks.flags.map((f) => ({ ...f, xy: city.project(f.at), f })).sort((a, b) => b.xy[1] - a.xy[1]);
    const up: Box[] = [...faces, ...shown.flatMap((to) => to?.box ?? [])];
    for (const [i, { xy, f }] of flags.entries()) {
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
      f.stem.style.height = `${lifts.get(f.el)! - (v.hidden.includes("places") || !week().placeOf(f.el.dataset.event!) ? 0 : 13)}px`;
      // The taller one stands behind, so that its stem crosses nobody's words.
      f.el.style.zIndex = String(Math.max(2, 100 - i));
      f.el.classList.toggle("dim", (!!v.event && f.el.ariaPressed !== "true") || !!v.adding || !!v.who);
    }

    // Where places crowd, the one looked at stays, then those with a flag, then homes; the rest wait for a closer look.
    const flagged = new Set(marks.flags.map((f) => f.el.dataset.event));
    const rank = ({ id, kind }: MapPlace) => (houses.has(id) ? -1 : id === v.place ? 0 : flagged.has(id) ? 1 : kind === "home" ? 2 : 3);
    // Nor does a quiet mark show from behind a card, or from behind those at a place.
    const behind = [...shown.flatMap((to) => to?.box ?? []), ...[...housed.keys()].flatMap((id) => { const face = faceOf.get(id); return face ? { ...face, w: 2 * DISC, h: 2 * DISC } : []; })];
    const icons: { l: (typeof marks.places)[number]; xy: [number, number] }[] = [];
    for (const l of [...marks.places].sort((a, b) => rank(a.place) - rank(b.place))) {
      const xy = base(l);
      const crowded = (rank(l.place) > 1 && icons.some((o) => Math.hypot(o.xy[0] - xy[0], o.xy[1] - xy[1]) < 22)) || (rank(l.place) > 0 && behind.some((b) => meet(b, { x: xy[0], y: xy[1], w: 20, h: 20 })));
      l.el.classList.toggle("off-map", crowded);
      if (!crowded) icons.push({ l, xy });
    }
    const taken: Box[] = [...up];
    for (const { l, xy } of icons) {
      measured(l);
      const inside = houses.get(l.place.id), shift = inward(xy[0], l.width);
      const covered = !inside && faces.some((f) => Math.hypot(f.x - xy[0], f.y - xy[1]) < 30);
      const name = { x: xy[0] + shift, y: xy[1] + (covered ? 62 : 34), w: l.width + 6, h: 22 };
      const clash = !inside && l.place.id !== v.place && (hidden(xy[0]) || name.y + 11 > free.bottom || taken.some((b) => meet(b, name)) || icons.some((o) => o.l !== l && meet({ x: o.xy[0], y: o.xy[1], w: 24, h: 24 }, name)));
      if (!clash && !inside) taken.push(name);
      l.el.classList.toggle("dim", !!inside && ((!!v.who && !inside.includes(v.who)) || !!v.event || !!v.adding));
      l.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      l.el.classList.toggle("under", covered);
      if (inside) continue;
      l.el.style.setProperty("--sx", `${shift}px`);
      l.el.style.setProperty("--sy", "0px");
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

  city.onPress((at) => aimed.get() && city.follow(at));

  return {
    frame, compose, changed, reread,
    /** Turn to what the page shows, wherever a hand has left the map. */
    turn() { following = true; compose(false, true); },
    /** A hand on the map: the camera stays where they put it. */
    letGo() { following = false; },
    resized() { if (following) compose(false); },
  };
}
