import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { CalendarDays, MapPin, MessageCircle, UsersRound, type LucideIcon } from "lucide-react";
import { lazy, useEffect, useRef, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import type { MapPlace, Person } from "../api/proposed";
import { q } from "../api/queries";
import { submit, type Asked } from "../api/submit";
import { askAbout } from "../conversation/state";
import { parts, t } from "../i18n";
import { nowMs } from "../now";
import { useAct } from "../shell/act";
import { Glaze } from "../shell/Glaze";
import { StatisticsComing } from "../people/StatisticsComing";
import { Late } from "../shell/Late";
import { Avatar, Avatars, hue, list, useNames } from "../shell/people";
import { RoomLine, useRoomName } from "../shell/rooms";
import { useMe } from "../shell/session";
import { hourMinute, weekdayOf } from "../time";
import { useGallery } from "../pictures/data";
import { Strip } from "../pictures/Strip";
import { Pin } from "../shell/drawings";
import { whichPlace } from "./here";
import { NotThere, Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { known, knownTogether, metAt, useReach, useWeek, type Part, type Week } from "./data";
import { EventRow, EventView } from "./Events";
import { placesOf } from "../threads/event";
import { instant, pickPerson, pickPlace, seek, showAt, showEveryone, startOf, toggleKind, useInstant, view, type Kind } from "./moment";
import { legAt, type Leg, type Track } from "./movement";
import { Block, Head, NAME, plain, PlaceMark, REFUSED, useGroupName, WhereToCome } from "./parts";
import { allPlaced, knownUntil, placed, signal, usePeople } from "./signal";
import { dayWords, guessesOf, legName, spanOf, useWhereNow, whereabouts } from "./words";

/** These two come by themselves: few open them, or they come after the rest, and what draws them is large. */
const Add = lazy(() => import("./Add").then((m) => ({ default: m.Add }))), Statistics = lazy(() => import("../people/Statistics").then((m) => ({ default: m.Statistics })));

const KINDS: [Kind, LucideIcon][] = [["people", UsersRound], ["events", CalendarDays], ["places", MapPin]];
const FAILED = { places: "read.places", events: "read.events", day: "read.theDay", dayPart: "read.partOfDay" } as const;
/** The days that a place says who came on. */
const LATELY = [0, -1, -2, -3], NO_DAYS: number[] = [];

const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
/** Where the page is one sheet over the map, a row that turns the map brings it back into sight. */
const toMap = (from: Element | null) => from?.closest(".deck")?.scrollTo({ top: 0, behavior: still() ? "auto" : "smooth" });

/** Everything on the map, in words: everyone, or the person, place, event or day being looked at. */
export function Panel() {
  const { who, place, event, adding: wanted, day } = view.use();
  const adding = wanted;
  const week = useWeek([0, day]);
  const { people, error, complete } = usePeople();
  const box = useRef<HTMLDivElement>(null);
  const shown = adding ? "add" : who ?? place ?? event ?? (day > 0 ? `day${day}` : "all");
  useFocus(box, shown);
  const person = week.tracks(0).find((tr) => tr.person.id === who)?.person;
  const at = place ? week.placeOf(place) : undefined;
  const coming = week.events.find((c) => c.event.thread === event);
  // What an address or a link leads to may be gone, or not be this person's to see: the two are not told apart.
  // Of a list that was not read whole nothing is said to be missing.
  const told = (part: Part) => part === "whole" || part === "unserved";
  const missing = (!!who && !!people && !person && (complete || people.some((p) => p.person.id === who))) || (!!place && !at && told(week.places)) || (!!event && !coming && told(week.coming));
  // Turned to another day, somebody who is looked at stays, though nothing of them may be there.
  const track = person && (week.tracks(day).find((tr) => tr.person.id === person.id) ?? { person, legs: [] });
  // What was asked for is waited for, and nothing else is put in its place meanwhile.
  const waits = (!people && !error && (!!who || week.places === "waits")) || (!!place && !at && week.places === "waits") || (!!event && !coming && week.coming === "waits");
  const body = adding ? <Late meanwhile={<Waiting many={4} />}><Add week={week} kind={adding} /></Late>
    : waits ? <Waiting what={t("read.map")} many={4} />
    : track ? <PersonDay week={week} track={track} />
    : at ? <PlaceView place={at} />
    : coming ? <EventView week={week} coming={coming} />
    : day > 0 && !missing && week.coming !== "unserved" ? <DayAhead week={week} day={day} />
    : <>{missing && <NotThere>{t("circle.notThere")}</NotThere>}<Everyone week={week} /></>;
  return (
    <Glaze className="panel">
      <div className="scrolls" ref={box}><div className="in swap" key={shown}>{body}</div></div>
    </Glaze>
  );
}

/** After a choice the heading of what was chosen takes the focus, and on the way back the row it was chosen from. */
function useFocus(box: { current: HTMLDivElement | null }, shown: string) {
  const was = useRef(shown);
  useEffect(() => {
    const from = was.current, el = box.current;
    was.current = shown;
    if (from === shown || !el) return;
    const on = document.activeElement;
    // Only where the row that was pressed has gone, or the choice was made on the map. Somebody who types elsewhere goes on.
    const lost = !on || on === document.body;
    if (shown !== "all") {
      el.scrollTo({ top: 0 });
      toMap(el);
      if (lost || on.closest(".marks")) el.querySelector<HTMLElement>("h2[tabindex]")?.focus({ preventScroll: true });
    } else if (lost) (el.querySelector<HTMLElement>(`[data-row="${CSS.escape(from)}"]`) ?? el.querySelector<HTMLElement>("button, a"))?.focus();
  }, [box, shown]);
}

const failedOf = (week: Week, days: readonly number[]) => week.failed.filter((f) => f.day === undefined || days.includes(f.day));
/** One notice for all that cannot be read of what is shown, which one press asks for again. */
export function Unread({ week, days }: { week: Week; days: readonly number[] }) {
  const { people, error } = usePeople(), reach = useReach();
  const failed = failedOf(week, days);
  // To ask for it again would change nothing.
  if (failed.length === 1 && failed[0]!.what === "day" && failed[0]!.day! < (reach ?? -Infinity)) return <p className="soft dayword">{t("circle.dayGone")}</p>;
  const what = [...new Set([...(error && !people ? ["read.whereabouts" as const] : []), ...failed.map((f) => (f.day !== undefined && days.length > 1 ? "read.fewDays" : FAILED[f.what]))])];
  return what.length > 0 && <ReadNotice error={error && !people ? error : failed[0]?.error} what={t(what.length > 1 ? "read.map" : what[0]!)} />;
}

/** That a day came only in part. Where a read of it failed, the notice says so already; and today, where somebody's phone has no signal, it is said of them alone. */
const Partly = ({ week, day }: { week: Week; day: number }) => {
  const quiet = day === 0 && [...signal.use().heard.values()].some((h) => h.stale);
  return week.day(day).part === "partly" && !quiet && !failedOf(week, [day]).some((f) => f.day === day) && <p className="soft dayword">{t("circle.dayPartly")}</p>;
};

function Everyone({ week }: { week: Week }) {
  const { day, hidden: off, live } = view.use();
  const { people: all, complete, isPending } = usePeople(), gallery = useGallery();
  const where = useWhereNow();
  const now = useInstant();
  const names = useNames();
  const d = week.day(day);
  const tracks = week.tracks(day);
  const others = (all ?? []).filter((p) => p.sharing !== "sharing");
  const together = knownTogether(d).filter((g) => g.from <= now || day < 0);
  const kinds = KINDS.filter(([kind]) => kind === "people" || week[kind === "events" ? "coming" : "places"] !== "unserved");
  const people = !off.includes("people");
  const away = !live && d.part === "unserved";
  // Of what could not be read, or not whole, it is not known that there is nothing.
  const known = [week.places, week.coming].every((part) => part === "whole" || part === "unserved");
  const nobody = !!all && complete && known && !all.length && !week.read.places.length && !week.events.length && day === 0;
  return (
    <>
      {kinds.length > 1 && <Kinds kinds={kinds} />}
      <Unread week={week} days={[day]} />
      {away && <NotYet week={week} />}
      {nobody && <Nothing drawn={<Pin />}><p>{t("circle.nothing")}</p>{week.coming === "whole" && week.places === "whole" && <p>{t("circle.nothingPlanned")}</p>}</Nothing>}
      {people && !away && <Block title={t("circle.people")}>
        {day !== 0 && d.part === "waits" && <Waiting what={t("read.theDay")} many={3} />}
        <Partly week={week} day={day} />
        {day !== 0 && d.part === "whole" && !tracks.length && <p className="soft">{t("circle.noMovement")}</p>}
        <ul className="list">
          {tracks.map((tr) => <PersonRow key={tr.person.id} week={week} track={tr} />)}
          {others.map(({ person }) => (
            <li key={person.id}>
              <Link className="li" to="/people/$id" params={{ id: person.id }}>
                <Avatar person={person} />
                <div><b>{names([person])}</b><div className="small soft">{where(person.id, now)}</div></div>
              </Link>
            </li>
          ))}
          {/* Whoever shares no position is named only by the read of positions. */}
          {isPending && <li><Waiting what={t("read.whereabouts")} many={1} /></li>}
          <li>
            <Link className="li" to="/nora" viewTransition>
              <img className="nv" src={emblem} alt="" />
              <div><b>Nora</b><div className="small soft">{t("circle.noraLine")}</div></div>
            </Link>
          </li>
        </ul>
        {!complete && <p className="small soft">{t("read.partly")}</p>}
      </Block>}
      {people && together.length > 0 && (
        <Block title={t("circle.together")}>
          <ul className="list">
            {together.map((g) => (
              <li key={g.id}>
                <button className="li" onClick={(e) => (showAt((g.from + Math.min(g.to, g.until)) / 2, [g.place ? week.placeOf(g.place)?.at : null]), toMap(e.currentTarget))}>
                  <div>
                    <b>{metAt(week, g, names)}</b>
                    <div className="small soft">{spanOf(g, g.until, g.people.map((p) => p.id))}</div>
                  </div>
                  <Avatars people={g.people} />
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
      {day === 0 && !off.includes("events") && !nobody && (week.events.length > 0 || week.coming === "whole") && (
        <Block title={t("circle.coming")}>
          {!week.events.length && <p className="soft">{t("circle.noEvents")}</p>}
          <ul className="list">{week.events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
          {week.coming === "partly" && <p className="small soft">{t("read.partly")}</p>}
        </Block>
      )}
      {!off.includes("places") && (["home", "saved"] as const).map((kind) => {
        const places = week.read.places.filter((p) => p.kind === kind);
        return places.length > 0 && (
          <Block key={kind} title={t(`place.${kind}`)}>
            <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={peopleAt(week, p, now, day, live)} />)}</ul>
          </Block>
        );
      })}
      {!off.includes("places") && week.places === "partly" && <p className="small soft">{t("read.partly")}</p>}
      {/* The newest pictures are of no day gone by. */}
      {gallery && !away && <Strip />}
      <Rooms />
      {!away && <NotYet week={week} />}
    </>
  );
}

function Kinds({ kinds }: { kinds: typeof KINDS }) {
  const { hidden } = view.use();
  return (
    <div className="kinds" role="group" aria-label={t("circle.shown")}>
      {kinds.map(([kind, Icon]) => (
        <button key={kind} aria-pressed={!hidden.includes(kind)} onClick={() => toggleKind(kind)}>
          <Icon className="i" aria-hidden="true" />
          {t(`circle.${kind}`)}
        </button>
      ))}
    </div>
  );
}

/** One line for all of the map that no route serves yet. */
function NotYet({ week }: { week: Week }) {
  const missing = [week.day(0).part === "unserved" && t("circle.pastDays"), week.places === "unserved" && t("circle.thePlaces"), week.coming === "unserved" && t("circle.thePlans")].filter((x): x is string => !!x);
  const what = list().format(missing);
  return missing.length > 0 && <p className="small soft notyet">{t("read.unserved", { what: what.charAt(0).toUpperCase() + what.slice(1) })}</p>;
}

/** What a place is and to whom, in a few words. */
function usePlaceLine(): (p: MapPlace) => string {
  const names = useNames(), roomName = useRoomName();
  const me = useMe()?.person.id;
  return (p) => {
    if (p.unit) {
      const by = p.saved_by ? names([p.saved_by], true) : t("place.whoLeft");
      return p.note ? t("place.savedWith", { names: by, note: p.note }) : t("place.savedBy", { names: by });
    }
    // Nobody saved a place that came with somebody's location, so it is told by the room that keeps it.
    if (p.kind === "saved") return t("place.keptIn", { circle: p.room ? roomName(p.room) : t("room.unnamed") });
    const others = p.people.filter((b) => b.id !== me);
    if (others.length === p.people.length) return t("place.homeOf", { names: names(others) });
    return others.length ? t("place.yourHomeWith", { names: names(others) }) : t("place.yourHome");
  };
}

export function PlaceRow({ place, here, linked = false }: { place: MapPlace; here: Person[]; linked?: boolean }) {
  const line = usePlaceLine();
  const row = (
    <>
      <PlaceMark place={place} />
      <div>
        <b>{place.name}</b>
        <div className="small soft">{line(place)}</div>
      </div>
      <Avatars people={here} />
    </>
  );
  return (
    <li>
      {linked ? <Link className="li" to="/circle" search={{ place: place.id }} viewTransition>{row}</Link> : <button className="li" data-row={place.id} onClick={() => pickPlace(place.id)}>{row}</button>}
    </li>
  );
}

/** Those known to be at a place at a moment. */
const peopleAt = (week: Week, place: MapPlace, ms: number, day: number, live: boolean): Person[] =>
  week.tracks(day).filter((tr) => whichPlace(week, tr, { ms, day, live }) === place.id).map((tr) => tr.person);

function PersonRow({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { live } = view.use();
  signal.use();
  const names = useNames();
  const w = whereabouts(week, track, ms, live);
  return (
    <li>
      <button className="li" data-row={track.person.id} onClick={() => pickPerson(track.person.id)}>
        <Avatar person={track.person} />
        <div>
          <b>{names([track.person])}</b>
          <div className="small soft swap" key={w.line}>{w.line || <WhereToCome />}</div>
        </div>
        <span className="small soft">{w.age}</span>
      </button>
    </li>
  );
}

function Rooms() {
  const rooms = useQuery(q.rooms);
  return (
    <Block title={t("circle.rooms")}>
      <Held read={rooms} what={t("read.rooms")}>{({ items }) => (
        <ul className="list">
          {items.map((r) => (
            <li key={r.id}>
              <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
                <RoomLine room={r} />
              </Link>
            </li>
          ))}
        </ul>
      )}</Held>
    </Block>
  );
}

function PersonDay({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { day, live } = view.use();
  signal.use();
  const names = useNames();
  const w = whereabouts(week, track, ms, live);
  const until = knownUntil(track.person.id);
  const { part } = week.day(day);
  const legs = known(track).reverse();
  const here = legAt(track, Math.min(ms, until));
  const name = names([track.person]), id = track.person.id;
  const met = knownTogether(week.day(day)).filter((g) => g.people.some((p) => p.id === id));
  const others = (l: Leg) => [...new Map(met.filter((g) => Math.min(g.to, g.until, l.to) > Math.max(g.from, l.from)).flatMap((g) => g.people).filter((p) => p.id !== id).map((p) => [p.id, p])).values()];
  return (
    <>
      <Head mark={<Avatar person={track.person} />} title={name} line={w.line} side={w.age || undefined} />
      <Unread week={week} days={[day]} />
      {part === "waits" && <Waiting what={t("read.theDay")} many={3} />}
      <Partly week={week} day={day} />
      {!live && part === "unserved" && <NotYet week={week} />}
      {part === "whole" && legs.length === 0 && until > startOf(day) && <p className="soft dayword">{t("circle.noMovement")}</p>}
      {legs.length > 0 && <ol className="line dayl" style={{ "--h": hue(track.person.id), "--k": "18px" } as CSSProperties}>
        {legs.map((l) => {
          const place = l.place ? week.placeOf(l.place) : undefined;
          const with_ = l.kind === "stay" ? others(l) : [];
          const title = legName(week, l, until);
          const detail = parts([spanOf(l, until, [id]), with_.length > 0 && t("move.with", { names: names(with_, true) })]);
          const show = () => (l === here && live ? seek(instant()) : showAt((l.from + Math.min(l.to, until)) / 2, l.kind === "stay" ? [l.at] : l.ways.flatMap((w) => w.line)));
          return (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={l === here || undefined}>
              <div className="ev">
                <button className="go" onClick={(e) => (show(), toMap(e.currentTarget))}>
                  <div className={l.kind === "trip" ? "soft" : undefined}>{title}</div>
                  <div className="small soft">{detail}</div>
                  {guessesOf(l, until).map((guess) => <div key={guess} className="small soft">{guess}</div>)}
                </button>
                <button className="ib ask" onClick={() => askAbout(place?.unit_primary ? { kind: "place", id: place.id, label: place.name } : { kind: "person", id: track.person.id, label: track.person.name })} aria-label={t("circle.askThis")}>
                  <MessageCircle className="i" aria-hidden="true" />
                </button>
              </div>
            </li>
          );
        })}
      </ol>}
      {day === 0 && <Late meanwhile={<StatisticsComing person={id} />}><Statistics person={id} /></Late>}
      <div className="acts">
        <Link className="b" to="/people/$id" params={{ id: track.person.id }}>{t("circle.aboutPerson", { name })}</Link>
      </div>
    </>
  );
}

/** Who is at a place now, or was at the moment shown. Nothing is said of a day still to come. */
function HereLine({ week, place }: { week: Week; place: MapPlace }) {
  const ms = useInstant();
  const { day, live } = view.use();
  signal.use();
  const names = useNames();
  const { part } = week.day(day);
  const { isPending } = usePeople();
  if (day > 0 || (!live && (place.unit || part === "unserved" || part === "waits"))) return null;
  // Until positions are read, "can't say" would be said of what is only still to come.
  if (day === 0 && isPending) return <div className="hereline"><Waiting what={t("read.whereabouts")} like="line" many={1} /></div>;
  const here = peopleAt(week, place, ms, day, live);
  const time = hourMinute(ms);
  // A gap in somebody's day, or nothing of it at all, is no word that they were elsewhere.
  const seen = (id: string) => { const tr = week.tracks(day).find((o) => o.person.id === id); return !!tr && !!legAt(tr, Math.min(ms, knownUntil(id))); };
  const sure = allPlaced(ms) && (live || (part === "whole" && week.tracks(0).every((tr) => seen(tr.person.id))));
  const line = here.length ? t(live ? "place.here" : "place.hereAt", { time, names: names(here, true) }) : t(sure ? (live ? "place.nobody" : "place.nobodyAt") : live ? "place.cantSay" : "place.cantSayAt", { time });
  return (
    <p className="hereline">
      {here.length > 0 && <Avatars people={here} />}
      <span className={here.length ? undefined : "soft"}>{line}</span>
    </p>
  );
}

function PlaceView({ place }: { place: MapPlace }) {
  const roomName = useRoomName();
  const { day: turned, hidden } = view.use();
  // The record of a day never names a place that somebody saved for their group, so that nobody came there cannot be said.
  const lately = place.unit ? NO_DAYS : LATELY;
  const week = useWeek([turned], lately);
  signal.use();
  const visits = lately.flatMap((day) => {
    const stays = week.tracks(day).flatMap((track) => {
      const { person } = track, until = knownUntil(person.id);
      return known(track).filter((l) => l.place === place.id).map((l) => ({ person, from: l.from, since: l.since ?? l.from, until: Math.min(l.to, until), on: l.on && (placed(person.id) || null) }));
    });
    const groups: { from: number; since: number; until: number; on: boolean | null; people: Person[] }[] = [];
    for (const { person, from, since, until, on } of stays.sort((a, b) => a.from - b.from)) {
      const g = groups.find((x) => from < x.until && until > x.from) ?? groups[groups.push({ from, since, until, on, people: [] }) - 1]!;
      g.since = Math.min(g.since, since);
      g.until = Math.max(g.until, until);
      // It goes on while one of them is there, and has no known end while one of them may be.
      g.on = g.on || on || (g.on === null || on === null ? null : false);
      if (!g.people.some((p) => p.id === person.id)) g.people.push(person);
    }
    return groups.reverse().map((g) => ({ ...g, day }));
  });
  const line = usePlaceLine(), group = useGroupName();
  const coming = hidden.includes("events") ? [] : week.events.filter(({ event }) => placesOf(event).includes(place.id));
  const days = lately.map((day) => week.day(day).part), shown = turned < -3 ? [...lately, turned] : lately;
  const some = days.some((d) => d !== "whole");
  const nobody = !visits.length && !peopleAt(week, place, nowMs(), 0, true).length;
  return (
    <>
      <Head mark={<PlaceMark place={place} />} title={place.name} line={line({ ...place, note: null })} />
      {place.note && <p className="said">{place.note}</p>}
      <HereLine week={week} place={place} />
      <Unread week={week} days={shown} />
      {coming.length > 0 && (
        <Block title={t("place.next")}>
          <ul className="list">{coming.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
        </Block>
      )}
      {!place.unit && days[0] !== "unserved" && <Block title={t("place.thisWeek")}>
        {days.includes("waits") ? <Waiting what={t("place.thisWeek")} /> : some ? !failedOf(week, LATELY).some((f) => f.day !== undefined) && <p className="soft">{t("circle.daysPartly")}</p> : nobody && <p className="soft">{t("place.noVisits")}</p>}
        <ul className="list">
          {visits.map((v) => (
            <li key={v.from}>
              <button className="li" onClick={(e) => (showAt((v.from + v.until) / 2, [place.at]), toMap(e.currentTarget))}>
                <div>
                  <b>{v.day ? weekdayOf(v.from, true) : t("circle.today")}</b>
                  <div className="small soft">{spanOf({ ...v, to: v.until }, v.until, [])}</div>
                </div>
                <Avatars people={v.people} />
              </button>
            </li>
          ))}
        </ul>
      </Block>}
      <p className="small soft" style={{ marginTop: 24 }}>{place.unit ? t("place.seenByGroup", { group: group(place.unit) }) : t("place.seenBy", { circle: place.room ? roomName(place.room) : t("room.unnamed") })}</p>
      {place.unit_primary && <div className="acts">
        <button className="b" onClick={() => askAbout({ kind: "place", id: place.id, label: place.name })}>
          <MessageCircle className="i" aria-hidden="true" />
          {t("circle.askThis")}
        </button>
      </div>}
      {place.revision !== null && <KeepPlace key={place.id} place={place} revision={place.revision} />}
    </>
  );
}

/** Another name for a place the viewer saved, or its end; once whoever saved it has left, anybody can end it and nobody rename it. Both say which state of it they mean, so that a change somebody made meanwhile is not undone. */
function KeepPlace({ place, revision }: { place: MapPlace; revision: number }) {
  const client = useQueryClient(), group = useGroupName(), mine = place.saved_by?.id === useMe()?.person.id;
  const [doing, setDoing] = useState<"rename" | "remove" | null>(null);
  const [name, setName] = useState(place.name);
  // The button that opened a question takes the keyboard back once it is over, unless somebody is elsewhere by then.
  const from = useRef<typeof doing>(null), asked = useRef<HTMLFormElement>(null);
  const over = () => {
    const on = document.activeElement;
    if (on && on !== document.body && !asked.current?.contains(on)) from.current = null;
    setDoing(null);
  };
  const { act, busy, failure } = useAct(REFUSED);
  const run = async (asked: Asked<"/v1/intake/operations">, then: () => void) => {
    if (await act((person) => submit("/v1/intake/operations", person, asked))) then();
    // Refused, it may have changed since it was read; what was typed stays.
    void client.invalidateQueries({ queryKey: q.mapPlaces.queryKey });
  };
  if (doing === "rename") return (
    <form ref={asked} className="addf keep swap" onSubmit={(e) => { e.preventDefault(); void run({ kind: "rename_place", subject: place.id, revision, name: plain(name) }, over); }}>
      <div className="field">
        <label htmlFor="place-name">{t("place.newName")}</label>
        <input id="place-name" className="input" value={name} maxLength={NAME} onChange={(e) => setName(e.target.value)} autoComplete="off" autoFocus required />
      </div>
      {failure}
      <div className="quickopts">
        <button className="b pri" disabled={busy || !plain(name) || plain(name) === place.name}>{t("place.saveName")}</button>
        <button type="button" className="b q" onClick={over}>{t("add.cancel")}</button>
      </div>
    </form>
  );
  if (doing === "remove") return (
    <div className="leave swap" role="group" aria-labelledby="place-remove">
      <span id="place-remove">{t("place.removeSure", { place: place.name, group: group(place.unit) })}</span>
      {failure}
      <div>
        <button className="b sm bad" disabled={busy} onClick={() => void run({ kind: "remove_place", subject: place.id, revision }, showEveryone)}>{t("place.remove")}</button>
        <button className="b sm q" autoFocus onClick={() => setDoing(null)}>{t("place.keep")}</button>
      </div>
    </div>
  );
  return (
    <div className="acts">
      {mine && <button className="b" autoFocus={from.current === "rename"} onClick={() => (setName(place.name), setDoing((from.current = "rename")))}>{t("place.rename")}</button>}
      <button className="b q" autoFocus={from.current === "remove"} onClick={() => setDoing((from.current = "remove"))}>{t("place.remove")}</button>
    </div>
  );
}

function DayAhead({ week, day }: { week: Week; day: number }) {
  const hidden = view.use().hidden.includes("events");
  const events = week.events.filter((c) => c.day === day);
  return (
    <>
      <h2 tabIndex={-1}>{dayWords(startOf(day))}</h2>
      <Unread week={week} days={[]} />
      {week.coming === "waits" && <Waiting what={t("read.events")} />}
      {hidden ? <div className="row1 dayword"><span className="soft">{t("circle.eventsHidden")}</span><button className="b sm" onClick={(e) => (e.currentTarget.closest(".in")!.querySelector("h2")!.focus(), toggleKind("events"))}>{t("circle.showEvents")}</button></div>
        : week.coming === "whole" && events.length === 0 && <p className="soft dayword">{t(week.events.length ? "circle.nothingAhead" : "circle.noEvents")}</p>}
      {!hidden && <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>}
    </>
  );
}
