import { useQuery } from "@tanstack/react-query";
import { Bookmark, Maximize, PartyPopper, Plus, Satellite, TrainFront } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { isDark } from "../shell/dark";
import { useOffline } from "../shell/online";
import { looks } from "../shell/looks";
import { Avatar, hue, useNames } from "../shell/people";
import { hourMinute, weekdayOf } from "../time";
import { bunches } from "./bunch";
import { beginsAt, useWeek, type Coming, type Week } from "./data";
import { drawing } from "./drawing";
import { ground, GROUNDS, PHOTO, setGround } from "./ground";
import { pickEvent, pickPerson, pickPlace, showDay, showEveryone, startAdding, startOf, useInstant, view } from "./moment";
import { EventIcon, PlaceIcon } from "./parts";
import { signal } from "./signal";

/** The city with the group on it at one moment: its people, what is planned and the places it keeps. */
export function CityMap() {
  const week = useWeek();
  const v = view.use();
  const down = signal.use().down !== null;
  const unread = useQuery(q.week).isError && !week;
  const root = useRef<HTMLDivElement>(null);
  const floor = useRef<HTMLDivElement>(null);
  const drawn = useRef<ReturnType<typeof drawing> | null>(null);
  const latest = useRef(week);
  latest.current = week;
  const [failed, setFailed] = useState(false);
  const ready = !!week;
  const together = bunches.use();
  const offline = useOffline();
  const waits = failed && offline;

  useEffect(() => {
    const el = floor.current;
    if (!el || !ready || waits) return;
    setFailed(false);
    let gone = false;
    let frame = 0;
    let off = () => {};
    const open = async () => {
      const { City } = await import("../map/city");
      const now = () => latest.current!;
      const c = await City.open(el, now().read.places[0]!.at, isDark(), ground.get(), () => drawn.current?.letGo());
      if (gone) return c.destroy();
      c.setRail(now().read.rail.line, now().read.rail.stations);
      const draw = (drawn.current = drawing(root.current!, c, now));
      const resized = new ResizeObserver(() => { c.setRoom(roomIn(root.current!)); draw.resized(); });
      resized.observe(root.current!);
      const offView = view.subscribe(() => draw.changed());
      const over = (e: WheelEvent) => { if ((e.target as Element).closest(".marks")) c.wheel(e); };
      const deck = root.current!;
      deck.addEventListener("wheel", over, { passive: false });
      let last = performance.now();
      const loop = (at: number) => {
        draw.frame(Math.min(100, at - last));
        last = at;
        frame = requestAnimationFrame(loop);
      };
      c.setRoom(roomIn(root.current!));
      draw.compose(true);
      frame = requestAnimationFrame(loop);
      off = () => (resized.disconnect(), offView(), deck.removeEventListener("wheel", over), c.destroy());
    };
    open().catch(() => setFailed(true));
    return () => {
      gone = true;
      cancelAnimationFrame(frame);
      off();
      drawn.current = null;
    };
  }, [ready, waits]);
  useLayoutEffect(() => drawn.current?.reread());

  return (
    <div className="map" ref={root} data-live={v.live && !down} data-adding={!!v.adding || undefined}>
      <div className="ground" ref={floor} aria-hidden="true" />
      {unread && <p className="nomap">{t("read.cantRead", { what: t("read.map") })}</p>}
      {failed && <p className="nomap">{t(offline ? "circle.mapOffline" : "circle.mapFailed")}</p>}
      {!failed && week && <Marks week={week} together={together} />}
      {!failed && <p className="outside glass" role="status">{t("circle.noStreets")}</p>}
      <div className="mtop">
        <When down={down} />
        <span className="sp" />
        {!v.live && <button className="b glass" onClick={() => showDay(0)}>{t("circle.backToNow")}</button>}
        {!v.adding && (
          <button className="b glass add" onClick={() => startAdding("event")}>
            <Plus className="i" aria-hidden="true" />
            <span>{t("add.open")}</span>
          </button>
        )}
        <button className="ib glass" aria-label={t("circle.everyone")} onClick={() => (showEveryone(), drawn.current?.compose(false))}>
          <Maximize className="i" aria-hidden="true" />
        </button>
      </div>
      <Grounds />
    </div>
  );
}

function Grounds() {
  const on = ground.use();
  return (
    <div className="grounds glass" role="group" aria-label={t("ground.label")}>
      {GROUNDS.filter((g) => g !== "photo" || PHOTO).map((g) => (
        <button key={g} aria-pressed={on === g} aria-label={t(`ground.${g}`)} title={t(`ground.${g}`)} onClick={() => setGround(g)}>
          {g === "photo" ? <Satellite className="i" aria-hidden="true" /> : t(`ground.${g}Short`)}
        </button>
      ))}
    </div>
  );
}

function Marks({ week, together }: { week: Week; together: string[][] }) {
  const v = view.use();
  const names = useNames();
  looks.use();
  const people = week.tracks(v.day).map((tr) => tr.person);
  const shows = (kind: "people" | "events" | "places") => !v.hidden.includes(kind);
  const events = v.day < 0 || (v.day === 0 && !v.live) ? [] : week.events.filter((c) => v.day === 0 || c.day === v.day);
  return (
    <div className="marks" data-bare={!shows("places") || undefined}>
      {week.read.places.filter((p) => shows("places") || p.id === v.place).map((p) => (
        <button key={p.id} className={`at plc ${p.kind}`} data-place={p.id} aria-label={p.name} aria-pressed={v.place === p.id} onClick={() => pickPlace(p.id)}>
          <i><PlaceIcon place={p} /></i>
          <span>{p.name}</span>
        </button>
      ))}
      {together.map((ids) => (
        <div key={ids.join()} className="at bond" data-bond={ids.join()} style={{ "--hues": ids.map((id) => `oklch(var(--hue-dot) ${hue(id)})`).join() } as React.CSSProperties}>
          <span className="live" />
          <b>{names(people.filter((p) => ids.includes(p.id)))}</b>
        </div>
      ))}
      {week.tracks(0).filter((tr) => shows("people") || tr.person.id === v.who).map(({ person }) => (
        <button key={person.id} className="at pin" data-person={person.id} style={{ "--h": hue(person.id) } as React.CSSProperties} aria-label={person.name} aria-pressed={v.who === person.id} onClick={() => pickPerson(person.id)}>
          <span className="live" />
          <i className="hd" />
          <i className="tb"><TrainFront aria-hidden="true" /></i>
          <Avatar person={person} />
          <b>{names([person])}</b>
        </button>
      ))}
      {events.filter(({ event }) => shows("events") || event.thread === v.event).flatMap((c) => c.event.places.filter((id) => week.placeOf(id)).map((id) => (
        <button
          key={c.event.thread + id} className={`at flag${c.event.places.length > 1 ? " open" : ""}`} data-event={id}
          aria-pressed={v.event === c.event.thread} aria-label={`${c.event.title}, ${flagTime(c)}, ${week.nameOf(id)}`} onClick={() => pickEvent(c.event.thread)}
        >
          <u />
          <span><i><EventIcon event={c.event} /></i><b>{c.event.title}</b>{flagTime(c)}</span>
        </button>
      )))}
      {v.adding && <div className="at drop"><u /><i>{v.adding === "event" ? <PartyPopper className="i" aria-hidden="true" /> : <Bookmark className="i" aria-hidden="true" />}</i></div>}
    </div>
  );
}

/** "20:00" today, "Wed 19:30" on another day, or the day alone while no time is known. */
function flagTime(c: Coming): string {
  const day = c.day ? weekdayOf(startOf(c.day)) : "";
  return [day, c.event.from ? hourMinute(beginsAt(c)) : ""].filter(Boolean).join(" ") || t("circle.today");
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
