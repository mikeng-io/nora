import { useNavigate } from "@tanstack/react-router";
import { Bookmark, Maximize, TrainFront, Utensils, Wrench } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { demo } from "../api/demo";
import type { LngLat } from "../api/proposed";
import { t } from "../i18n";
import type { City } from "../map/city";
import { personRgb } from "../map/gl";
import type { Route } from "../map/routes";
import { isDark } from "../shell/dark";
import { Avatar, hue } from "../shell/people";
import { hourMinute, weekdayOf } from "../time";
import { lostSince, useWeek, type Week } from "./data";
import { advance, instant, pickPerson, pickPlace, showDay, showEveryone, startOf, useInstant, view, type View } from "./moment";
import { FIX, legAt, liveAt, placeAt, runAt, type Live, type Track } from "./movement";

const ICON = { repair: Wrench, meal: Utensils };
const TRAIN = 180;

/** The city and everyone in it at one moment, drawn over streets the portal serves itself. */
export function CityMap() {
  const week = useWeek();
  const v = view.use();
  const down = demo.locationDown.use();
  const root = useRef<HTMLDivElement>(null);
  const ground = useRef<HTMLDivElement>(null);
  const drawn = useRef<ReturnType<typeof drawing> | null>(null);
  const [failed, setFailed] = useState(false);
  const following = useRef(true);
  const navigate = useNavigate();
  const coming = week?.day(v.day)?.coming ?? [];

  useEffect(() => {
    const el = ground.current;
    if (!el || !week) return;
    let gone = false;
    let frame = 0;
    let off = () => {};
    const open = async () => {
      const { City } = await import("../map/city");
      const c = await City.open(el, week.read.places[0]!.at, isDark(), () => { following.current = false; });
      if (gone) return c.destroy();
      c.setRail(week.read.rail.line, week.read.rail.stations);
      const draw = (drawn.current = drawing(root.current!, c, week, following));
      const resized = new ResizeObserver(() => { c.setRoom(roomIn(root.current!)); if (following.current) draw.compose(false); });
      resized.observe(root.current!);
      const offView = view.subscribe(() => draw.changed());
      let last = performance.now();
      const loop = (now: number) => {
        draw.frame(Math.min(100, now - last));
        last = now;
        frame = requestAnimationFrame(loop);
      };
      c.setRoom(roomIn(root.current!));
      draw.compose(true);
      frame = requestAnimationFrame(loop);
      off = () => (resized.disconnect(), offView(), c.destroy());
    };
    open().catch(() => setFailed(true));
    return () => {
      gone = true;
      cancelAnimationFrame(frame);
      off();
      drawn.current = null;
    };
  }, [week]);

  return (
    <div className="map" ref={root} data-live={v.live && !down}>
      <div className="ground" ref={ground} aria-hidden="true" />
      {failed && <p className="nomap">{t("circle.mapFailed")}</p>}
      {!failed && week && (
        <div className="marks">
          {week.read.places.map((p) => (
            <button key={p.id} className={`at plc ${p.kind}`} data-place={p.id} aria-label={p.name} aria-pressed={v.place === p.id} onClick={() => pickPlace(p.id)}>
              <i>{p.kind === "saved" && <Bookmark aria-hidden="true" />}</i>
              <span>{p.name}</span>
            </button>
          ))}
          {week.tracks(0).map(({ person }) => (
            <button key={person.id} className="at pin" data-person={person.id} style={{ "--h": hue(person.id) } as React.CSSProperties} aria-label={person.name} aria-pressed={v.who === person.id} onClick={() => pickPerson(person.id)}>
              <span className="live" />
              <i className="hd" />
              <i className="tb"><TrainFront aria-hidden="true" /></i>
              <Avatar person={person} />
            </button>
          ))}
          {coming.flatMap((e) => e.places.map((id) => {
            const Icon = ICON[e.icon];
            return (
              <button key={e.thread + id} className={`at evp${e.places.length > 1 ? " maybe" : ""}`} data-coming={id} aria-label={`${e.title}, ${week.nameOf(id)}`} onClick={() => void navigate({ to: "/threads/$id", params: { id: e.thread }, viewTransition: true })}>
                <i><Icon aria-hidden="true" /></i>
              </button>
            );
          }))}
        </div>
      )}
      <div className="mtop">
        <When down={down} />
        <span className="sp" />
        {!v.live && <button className="b glass" onClick={() => showDay(0)}>{t("circle.backToNow")}</button>}
        <button className="ib glass" aria-label={t("circle.everyone")} onClick={() => (showEveryone(), drawn.current?.compose(false))}>
          <Maximize className="i" aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

function When({ down }: { down: boolean }) {
  const v = view.use();
  const ms = useInstant();
  const state = v.day > 0 ? "ahead" : v.live ? (down ? "bad" : "") : "past";
  const day = v.day === 0 ? t("circle.today") : weekdayOf(startOf(v.day), true);
  return (
    <div className={`when glass ${state}`} role="status" aria-live={v.playing ? "off" : "polite"}>
      <span>{v.day > 0 ? day : v.live ? t(down ? "circle.cantCheckNow" : "circle.now") : `${day} `}</span>
      {v.day <= 0 && !down && <span className="mono">{hourMinute(ms)}</span>}
    </div>
  );
}

/** What the page's panels cover of the map, so the camera looks past them. */
function roomIn(map: HTMLElement) {
  const m = map.getBoundingClientRect();
  const deck = map.parentElement!;
  const p = deck.querySelector(".panel")!.getBoundingClientRect();
  const b = deck.querySelector(".time")!.getBoundingClientRect();
  const beside = p.left < m.right && p.right - m.left < m.width / 2 && p.top < m.bottom - 40;
  return { top: 56, right: 0, left: beside ? p.right - m.left : 0, bottom: beside && b.top < m.bottom ? m.bottom - b.top : 0 };
}

/** Puts one frame of the page's moment on the map: the sun, the people, their routes and the camera. */
function drawing(root: HTMLElement, city: City, week: Week, following: { current: boolean }) {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const pins = [...root.querySelectorAll<HTMLElement>("[data-person]")].map((el) => ({ el, id: el.dataset.person!, side: 0, turn: 0, head: el.querySelector<HTMLElement>(".hd")! }));
  let shown: View = view.get();
  let inked = "";
  const born = new Map<string, number>();

  const moving = (ms: number) => week.tracks(view.get().day).some((tr) => (!shown.who || tr.person.id === shown.who) && legAt(tr, ms)?.kind === "trip");
  const whole = (tr: Track, until: number): LngLat[] => tr.legs.filter((l) => l.from <= until).flatMap((l) => (l.kind === "stay" ? (l.at ? [l.at] : []) : l.line));

  function compose(jump: boolean) {
    const v = view.get();
    const at = instant();
    const track = week.tracks(v.day).find((tr) => tr.person.id === v.who);
    if (v.look) city.frame(v.look, { closest: 16.2 });
    else if (v.place) city.frame([week.placeOf(v.place)!.at], { closest: 16.4, pitch: 60 });
    else if (track && (v.live || v.playing)) city.follow(placeAt(track, at) ?? week.read.places[0]!.at, v.live ? 15.7 : 15.2);
    else if (track) city.frame(whole(track, at), { closest: 16 });
    else if (v.day > 0) {
      const ps = (week.day(v.day)?.coming ?? []).flatMap((e) => e.places.map((id) => week.placeOf(id)!.at));
      city.frame(ps.length ? ps : everywhere(), { closest: 16 });
    } else city.frame(everywhere(), { closest: 16 });
    if (jump) city.tick(16, true);
  }
  const everywhere = () => [...week.read.places.map((p) => p.at), ...week.tracks(view.get().day).map((tr) => placeAt(tr, instant()))].filter((p): p is LngLat => !!p);

  function changed() {
    const v = view.get();
    const moved = v.who !== shown.who || v.place !== shown.place || v.day !== shown.day || v.look !== shown.look || v.live !== shown.live || (v.playing && !shown.playing);
    shown = v;
    city.setRing(v.place ? week.placeOf(v.place) ?? null : null);
    if (!moved) return;
    // Moving the scrubber keeps the camera where it is; a new choice turns it.
    following.current = true;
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

    const tracks = week.tracks(v.day);
    const spots = new Map<string, Live | null>();
    for (const tr of tracks) {
      const l = v.live ? liveAt(tr, at, lostSince(tr.person.id)) : null;
      const p = v.live ? l?.at : placeAt(tr, at);
      spots.set(tr.person.id, people && p ? { at: p, ahead: v.live ? l!.ahead : null, guess: legAt(tr, at)?.by === "train" } : null);
    }

    const chosen = tracks.find((tr) => tr.person.id === v.who);
    const here = chosen && spots.get(chosen.person.id);
    const riding = !!here && legAt(chosen!, at)?.by === "train";
    if (here && following.current && (v.live || v.playing) && !v.look) city.follow(here.at, riding ? 14.9 : v.live ? 15.7 : 15.2);
    city.setUnder(riding);
    city.tick(dt);
    ink(chosen && people ? chosen : undefined, at, v);
    place(spots, v, dt);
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

  const labels = [...root.querySelectorAll<HTMLElement>("[data-place]")].map((el) => ({ el, place: week.placeOf(el.dataset.place!)!, width: 0 }));

  /** Pictures and names keep their size and are only moved. */
  function place(spots: Map<string, Live | null>, v: View, dt: number) {
    const glide = reduce ? 1 : 1 - Math.exp(-dt / 110);
    const at = new Map([...spots].flatMap(([id, s]) => (s ? [[id, city.project(s.at)] as const] : [])));
    for (const pin of pins) {
      const xy = at.get(pin.id);
      pin.el.classList.toggle("off-map", !xy);
      if (!xy) continue;
      const near = [...at].filter(([, q]) => Math.hypot(q[0] - xy[0], q[1] - xy[1]) < 26).map(([id]) => id);
      pin.side += ((near.indexOf(pin.id) - (near.length - 1) / 2) * 30 - pin.side) * glide;
      pin.el.style.transform = `translate(${xy[0] + pin.side}px,${xy[1]}px)`;
      const s = spots.get(pin.id)!;
      pin.el.classList.toggle("dim", !!v.who && v.who !== pin.id);
      pin.el.classList.toggle("est", s.guess);
      pin.el.classList.toggle("quiet", v.live && lostSince(pin.id) !== null);
      pin.el.classList.toggle("going", !!s.ahead);
      if (s.ahead) {
        const to = city.project(s.ahead);
        const turn = Math.atan2(to[1] - xy[1], to[0] - xy[0]);
        pin.turn += Math.atan2(Math.sin(turn - pin.turn), Math.cos(turn - pin.turn)) * glide;
        pin.head.style.transform = `rotate(${pin.turn}rad) translateX(30px)`;
      }
    }
    const events = [...root.querySelectorAll<HTMLElement>("[data-coming]")].map((el) => {
      const xy = city.project(week.placeOf(el.dataset.coming!)!.at);
      el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      return xy;
    });
    const taken: [number, number, number][] = [];
    for (const l of labels) {
      const xy = city.project(l.place.at);
      l.width ||= l.el.offsetWidth;
      const covered = [...at.values(), ...events].some((q) => Math.hypot(q[0] - xy[0], q[1] - xy[1]) < 30);
      const clash = taken.some(([x, y, w]) => Math.abs(x - xy[0]) < (w + l.width) / 2 + 4 && Math.abs(y - xy[1]) < 22);
      if (!clash) taken.push([xy[0], xy[1], l.width]);
      l.el.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
      l.el.classList.toggle("under", covered);
      l.el.classList.toggle("off-map", clash && v.place !== l.place.id);
    }
  }

  return { frame, compose, changed };
}
