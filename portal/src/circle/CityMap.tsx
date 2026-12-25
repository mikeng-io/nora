import { Bookmark, Maximize, PartyPopper, Plus } from "lucide-react";
import { Button, Glass, SegmentedControl } from "glisse";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { t } from "../i18n";
import { isDark } from "../shell/dark";
import { useOffline } from "../shell/online";
import { looks } from "../shell/looks";
import { Avatar, hue, useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { dayLabel, hourMinute, weekdayOf } from "../time";
import { bunches } from "./bunch";
import { beginsAt, useWeek, type Coming, type Week } from "./data";
import { drawing } from "./drawing";
import { ground, GROUNDS, setGround, type Ground } from "./ground";
import { aimed, instant, pickEvent, pickPerson, pickPlace, showDay, showEveryone, startAdding, startOf, undrawn, useInstant, view } from "./moment";
import { eventTime, titleOf } from "./Events";
import { here, lengthAt } from "./here";
import { EventIcon, PlaceIcon } from "./parts";
import type { MapPlace } from "../api/proposed";
import type { City } from "../map/city";
import type { Track } from "./movement";
import { signal, usePeople } from "./signal";
import { dayWords, staysFor } from "./words";

const canDraw = () => !!document.createElement("canvas").getContext("webgl2");

/** The city with the group on it at one moment: its people, what is planned and the places it keeps. */
export function CityMap() {
  const v = view.use();
  const week = useWeek([0, v.day]);
  const down = signal.use().down !== null;
  const { isPending } = usePeople();
  const root = useRef<HTMLDivElement>(null);
  const floor = useRef<HTMLDivElement>(null);
  const drawn = useRef<ReturnType<typeof drawing> | null>(null);
  const latest = useRef(week);
  latest.current = week;
  const [failed, setFailed] = useState<"device" | "files" | null>(null);
  const [city, setCity] = useState<Pick<City, "name" | "credited"> | null>(null);
  const together = bunches.use();
  const offline = useOffline();
  const waits = !!failed && offline;
  const adding = v.adding;
  const pin = aimed.use() ? adding : null;
  const named = t(pin ? "circle.mapPin" : "circle.mapName");

  // The ground needs none of what lies on it, so it is there from the first moment and stays whatever is read.
  useEffect(() => {
    const el = floor.current;
    if (!el || waits) return;
    setFailed(null);
    let gone = false;
    let frame = 0;
    let off = () => {};
    const open = async () => {
      const { City } = await import("../map/city");
      const c = await City.open(el, isDark(), ground.get(), named, () => drawn.current?.letGo());
      if (gone) return c.destroy();
      const deck = root.current!;
      c.setRoom(roomIn(deck));
      const draw = (drawn.current = drawing(deck, c, () => latest.current));
      const resized = new ResizeObserver(() => { c.setRoom(roomIn(deck)); draw.resized(); });
      // The conversation opens over the map without changing its size.
      for (const part of [deck, deck.querySelector(".mtop"), document.querySelector(".convo"), document.querySelector(".rail")]) if (part) resized.observe(part);
      const offView = view.subscribe(() => draw.changed());
      const over = (e: WheelEvent) => { if ((e.target as Element).closest(".marks")) c.wheel(e); };
      deck.addEventListener("wheel", over, { passive: false });
      let last = performance.now();
      const loop = (at: number) => {
        draw.frame(Math.min(100, at - last));
        last = at;
        frame = requestAnimationFrame(loop);
      };
      draw.reread();
      draw.compose(true);
      frame = requestAnimationFrame(loop);
      setCity(c);
      off = () => (resized.disconnect(), offView(), deck.removeEventListener("wheel", over), c.destroy());
    };
    open().catch(() => setFailed(canDraw() ? "files" : "device"));
    return () => {
      gone = true;
      cancelAnimationFrame(frame);
      off();
      drawn.current = null;
      setCity(null);
    };
  }, [waits]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { undrawn.set(!!failed); return () => undrawn.set(false); }, [failed]);
  useLayoutEffect(() => drawn.current?.reread());
  useEffect(() => city?.name(named), [city, named]);
  const found = week.events.some(({ event }) => week.spotsOf(event).some((s) => !s.saved)) ? t("event.placeData") : null;
  useEffect(() => city?.credited(found), [city, found]);

  return (
    <div className="map" ref={root} data-live={v.live && !down} data-adding={!!pin || undefined}>
      <div className="ground" ref={floor} />
      {/* The words beside it say that it is still to come, or that it cannot be read. */}
      {isPending && <Waiting like="map" />}
      {failed && <p className="nomap"><span>{t(offline ? "circle.mapOffline" : failed === "device" ? "circle.mapFailed" : "circle.mapFiles")}</span></p>}
      {!failed && <Marks week={week} together={together} adding={pin} onPick={() => drawn.current?.turn()} />}
      {!failed && <Glass className="outside" role="status">{t("circle.noStreets")}</Glass>}
      <div className="mtop">
        <When down={down} />
        <div className="tools">
          <Grounds />
          {!adding && (
            <Button icon={<Plus aria-hidden="true" />} aria-label={t("add.open")} onClick={() => startAdding("event")}><span className="word">{t("add.open")}</span></Button>
          )}
          <Button icon={<Maximize aria-hidden="true" />} aria-label={t("circle.everyone")} title={t("circle.everyone")} onClick={() => (showEveryone(), drawn.current?.turn())} />
        </div>
      </div>
    </div>
  );
}

function Grounds() {
  const on = ground.use();
  return (
    <SegmentedControl aria-label={t("ground.label")} value={on} onValueChange={(g) => setGround(g as Ground)} items={GROUNDS.map((g) => ({ value: g, label: <span title={t(`ground.${g}`)}>{t(`ground.${g}Short`)}</span> }))} />
  );
}

/** A press on any mark turns the camera to it, also on the one that was chosen before a hand moved the map away. */
function Marks({ week, together, adding, onPick }: { week: Week; together: string[][]; adding: "event" | "place" | null; onPick: () => void }) {
  const v = view.use();
  const names = useNames();
  looks.use();
  const standing = here.use();
  const people = week.tracks(0).map((tr) => tr.person);
  const shows = (kind: "people" | "events" | "places") => !v.hidden.includes(kind);
  const events = v.day < 0 || (v.day === 0 && !v.live) ? [] : week.events.filter((c) => v.day === 0 || c.day === v.day);
  return (
    <div className="marks" data-bare={!shows("places") || undefined} onClick={onPick}>
      {week.read.places.filter((p) => shows("places") || p.id === v.place).map((p) => (
        <PlaceOnMap key={p.id} week={week} place={p} ids={standing.get(p.id)} />
      ))}
      {together.map((ids) => (
        <div key={ids.join()} className="at bond" data-bond={ids.join()} style={{ "--hues": ids.map((id) => `oklch(var(--hue-dot) ${hue(id)})`).join() } as React.CSSProperties}>
          <span className="live" />
          <b>{names(people.filter((p) => ids.includes(p.id)))}</b>
        </div>
      ))}
      {week.tracks(0).filter((tr) => shows("people") || tr.person.id === v.who).map(({ person }) => (
        <button key={person.id} className="at pin" data-person={person.id} style={{ "--h": hue(person.id) } as React.CSSProperties} aria-label={names([person])} aria-pressed={v.who === person.id} onClick={() => pickPerson(person.id)}>
          <span className="live" />
          <i className="hd" />
          <Avatar person={person} />
          <b>{names([person])}<Length id={person.id} /></b>
        </button>
      ))}
      {events.filter(({ event }) => shows("events") || event.thread === v.event).flatMap((c) => week.spotsOf(c.event).map((spot) => (
        <button
          key={c.event.thread + spot.key} className={`at flag${c.event.places.length > 1 ? " open" : ""}`} data-event={spot.key} data-at={JSON.stringify(spot.at)}
          aria-pressed={v.event === c.event.thread} aria-label={`${titleOf(c.event)}, ${flagTime(c)}, ${spot.name}`} onClick={() => pickEvent(c.event.thread)}
        >
          <u />
          <span><i><EventIcon /></i><b>{titleOf(c.event)}</b>{flagTime(c)}</span>
        </button>
      )))}
      {adding && <div className="at drop"><u /><i>{adding === "event" ? <PartyPopper className="i" aria-hidden="true" /> : <Bookmark className="i" aria-hidden="true" />}</i></div>}
    </div>
  );
}

/** How many of those at a place are named on its mark. */
const NAMED = 3;
/** A place. While somebody is there it is lit, and says who and for how long. */
function PlaceOnMap({ week, place, ids }: { week: Week; place: MapPlace; ids: readonly string[] | undefined }) {
  const v = view.use(), names = useNames();
  const people = ids?.flatMap((id) => week.tracks(v.day).find((tr) => tr.person.id === id) ?? []) ?? [], lit = people.length > 0;
  return (
    <button
      className={`at plc ${place.kind}${lit ? " lit" : ""}`} data-place={place.id} style={{ "--n": people.length || 1 } as React.CSSProperties}
      aria-label={lit ? `${place.name}. ${t(v.live ? "place.here" : "place.hereAt", { names: names(people.map((tr) => tr.person), true), time: hourMinute(instant()) })}` : place.name}
      aria-pressed={v.place === place.id} onClick={() => pickPlace(place.id)}
    >
      <u />
      {!lit && <i><PlaceIcon place={place} /></i>}
      <span>{lit ? <><b><PlaceIcon place={place} />{place.name}</b>{people.slice(0, NAMED).map((tr) => <StaysThere key={tr.person.id} track={tr} />)}{people.length > NAMED && <em>+{people.length - NAMED}</em>}</> : place.name}</span>
    </button>
  );
}
/** How long somebody has been where they rest, beside their name. */
function Length({ id }: { id: string }) {
  const ms = useInstant(), newest = signal.use().heard.get(id), time = view.use().live && newest && !newest.driving ? staysFor(newest, ms) : null;
  return time && <small>{time}</small>;
}
function StaysThere({ track }: { track: Track }) {
  const ms = useInstant(), { day, live } = view.use();
  signal.use();
  return <em>{useNames()([track.person])}<small>{lengthAt(track, { ms, day, live })}</small></em>;
}

/** "20:00" today, "Wed 19:30" on another day and "5 Jan 19:30" on one far off, or the day alone while no time is known. */
function flagTime(c: Coming): string {
  if (c.day < 0) return eventTime(c);
  const day = !c.day ? "" : Math.abs(c.day) < 7 ? weekdayOf(startOf(c.day)) : dayLabel(startOf(c.day));
  return [day, c.event.from ? hourMinute(beginsAt(c)) : ""].filter(Boolean).join(" ") || t("circle.today");
}

function When({ down }: { down: boolean }) {
  const v = view.use();
  const ms = useInstant();
  const state = v.day > 0 ? "ahead" : v.live ? (down ? "bad" : "") : "past";
  const day = v.day === 0 ? t("circle.today") : dayWords(startOf(v.day));
  return (
    <Glass className={`when ${state}`}>
      <span role="status" aria-live={v.playing ? "off" : "polite"}>
        {v.live ? t(down ? "circle.cantCheckNow" : "circle.now") : day}
        {v.day <= 0 && !(v.live && down) && <span className="mono"> {hourMinute(ms)}</span>}
      </span>
      {!v.live && <button type="button" onClick={() => showDay(0)}>{t("circle.backToNow")}</button>}
    </Glass>
  );
}

/** What the page's panels cover of the map, so the camera looks past them. */
function roomIn(map: HTMLElement) {
  const m = map.getBoundingClientRect();
  const deck = map.parentElement!;
  const p = deck.querySelector(".panel")!.getBoundingClientRect();
  const time = deck.querySelector(".time");
  // On a wide page the menu and the conversation are glass too, and the map goes on behind them.
  const over = (side: ".rail" | ".convo") => { const r = document.querySelector(side); return r && getComputedStyle(r).position === "sticky" && getComputedStyle(r).visibility !== "hidden" ? r.getBoundingClientRect() : null; };
  const beside = p.left < m.right && p.right - m.left < m.width / 2 && p.top < m.bottom - 40;
  const b = time?.getBoundingClientRect();
  // Where the page is one sheet, what follows the map lies over its foot by as much as it is drawn up.
  const lap = Math.max(0, -parseFloat(getComputedStyle(map.nextElementSibling ?? map).marginTop) || 0);
  const top = Math.max(0, map.querySelector(".mtop")!.getBoundingClientRect().bottom - m.top);
  // The map's credit hangs below the controls, however many rows they take.
  map.style.setProperty("--below", `${top}px`);
  return {
    top,
    right: Math.max(0, m.right - (over(".convo")?.left ?? m.right)),
    left: beside ? p.right - m.left : Math.max(0, (over(".rail")?.right ?? m.left) - m.left),
    bottom: beside ? (b && b.top < m.bottom ? m.bottom - b.top : 0) : lap,
  };
}
