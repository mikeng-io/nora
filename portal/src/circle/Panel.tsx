import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { CalendarDays, MapPin, MessageCircle, UsersRound, type LucideIcon } from "lucide-react";
import { useEffect, useRef, type CSSProperties } from "react";
import { refers } from "../api/messages";
import type { MapPlace, Person } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { parts, t } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { Avatar, Avatars, hue, platformName, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { hourMinute, weekdayOf } from "../time";
import { Strip } from "../pictures/Strip";
import { Add } from "./Add";
import { Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { known, knownTogether, useWeek, type Week } from "./data";
import { EventRow, EventView } from "./Events";
import { instant, MINUTE, pickPerson, pickPlace, seek, showAt, showEveryone, startOf, toggleKind, useInstant, view, type Kind } from "./moment";
import { legAt, type Leg, type Track } from "./movement";
import { Block, Head, PlaceMark } from "./parts";
import { allPlaced, knownUntil, placed, signal } from "./signal";
import { legHow, legName, spanOf, useWhereNow, whereabouts } from "./words";

const KINDS: [Kind, LucideIcon][] = [["people", UsersRound], ["events", CalendarDays], ["places", MapPin]];

/** Everything on the map, in words: everyone, or the person, place, event or day being looked at. */
export function Panel() {
  const week = useWeek();
  const read = useQuery(q.week);
  const { sharing } = signal.use();
  const { who, place, event, adding, day } = view.use();
  // Someone who stops sharing while they are looked at, or of whom it cannot be told, leaves the page with everyone else on it.
  useEffect(() => { if (who && sharing && sharing.get(who) !== "sharing") showEveryone(); }, [who, sharing]);
  const box = useRef<HTMLDivElement>(null);
  const shown = adding ?? who ?? place ?? event ?? (day > 0 ? `day${day}` : "all");
  // Another subject begins at its top. What is there from the first is left where somebody comes back to it.
  const was = useRef(shown);
  useEffect(() => { if (was.current !== shown) box.current?.scrollTo({ top: 0 }); was.current = shown; }, [shown]);
  const track = week?.tracks(day).find((tr) => tr.person.id === who);
  const at = place ? week?.placeOf(place) : undefined;
  const coming = week?.events.find((c) => c.event.thread === event);
  const body = !week ? read.error ? <ReadNotice error={read.error} what={t("read.map")} /> : read.data ? <Nothing>{t("circle.nothing")}</Nothing> : <Waiting what={t("read.map")} many={4} />
    : !week.day(day) ? <p className="soft">{t("circle.noDay")}</p>
    : adding ? <Add week={week} kind={adding} />
    : track ? <PersonDay week={week} track={track} />
    : at ? <PlaceView week={week} place={at} />
    : coming ? <EventView week={week} coming={coming} />
    : day > 0 ? <DayAhead week={week} day={day} />
    : <Everyone week={week} />;
  return (
    <Glaze className="panel">
      <div className="scrolls" ref={box}>{body && <div className="in swap" key={adding ? "add" : shown}>{body}</div>}</div>
    </Glaze>
  );
}

function Everyone({ week }: { week: Week }) {
  const { day, hidden: off } = view.use();
  const positions = useQuery(q.positions).data?.payload?.items ?? [];
  const where = useWhereNow();
  const tracks = week.tracks(day);
  const others = positions.filter((p) => (p.sharing !== "sharing" || day === 0) && !tracks.some((tr) => tr.person.id === p.person_id));
  const d = week.day(day);
  const now = useInstant();
  const together = knownTogether(d).filter((g) => g.from <= now || day < 0);
  const people = !off.includes("people");
  return (
    <>
      <div className="kinds" role="group" aria-label={t("circle.shown")}>
        {KINDS.map(([kind, Icon]) => (
          <button key={kind} aria-pressed={!off.includes(kind)} onClick={() => toggleKind(kind)}>
            <Icon className="i" aria-hidden="true" />
            {t(`circle.${kind}`)}
          </button>
        ))}
      </div>
      {people && <Block title={t("circle.people")}>
        <ul className="list">
          {tracks.map((tr) => <PersonRow key={tr.person.id} week={week} track={tr} />)}
          {others.map((p) => (
            <li key={p.person_id}>
              <Link className="li" to="/people/$id" params={{ id: p.person_id }}>
                <Avatar person={{ id: p.person_id, name: p.name }} />
                <div><b>{p.name}</b><div className="small soft">{where(p.person_id, now)}</div></div>
              </Link>
            </li>
          ))}
        </ul>
      </Block>}
      {people && together.length > 0 && (
        <Block title={t("circle.together")}>
          <ul className="list">
            {together.map((g) => (
              <li key={g.label}>
                <button className="li" onClick={() => showAt((g.from + Math.min(g.to, g.until)) / 2, [week.placeOf(g.place)?.at])}>
                  <div>
                    <b>{g.label}</b>
                    <div className="small soft">{spanOf(g, g.until, g.people.every((p) => placed(p.id)))}</div>
                  </div>
                  <Avatars people={g.people} />
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
      {day === 0 && !off.includes("events") && week.events.length > 0 && (
        <Block title={t("circle.coming")}>
          <ul className="list">{week.events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
        </Block>
      )}
      {!off.includes("places") && (["home", "saved", "public"] as const).map((kind) => {
        const places = week.read.places.filter((p) => p.kind === kind);
        return places.length > 0 && (
          <Block key={kind} title={t(`place.${kind}`)}>
            <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={peopleAt(week, p.id, now)} />)}</ul>
          </Block>
        );
      })}
      <Strip />
      <Rooms />
    </>
  );
}

/** What a place is and to whom, in a few words. */
function usePlaceLine(): (p: MapPlace) => string {
  const names = useNames();
  const me = useMe()?.person.id;
  return (p) => {
    if (p.kind === "public") return t(p.use ? `place.use.${p.use}` : "place.use.other");
    if (p.kind === "saved") return p.note ? t("place.savedWith", { names: names(p.by, true), note: p.note }) : t("place.savedBy", { names: names(p.by, true) });
    const others = p.by.filter((b) => b.id !== me);
    if (others.length === p.by.length) return t("place.homeOf", { names: names(others) });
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
      {linked ? <Link className="li" to="/circle" search={{ place: place.id }} viewTransition>{row}</Link> : <button className="li" onClick={() => pickPlace(place.id)}>{row}</button>}
    </li>
  );
}

/** Those known to be at a place at a moment. Nobody is put there by a position that has gone quiet. */
function peopleAt(week: Week, place: string, ms: number): Person[] {
  const { day } = view.get();
  if (day > 0) return [];
  return week.tracks(day).filter((tr) => placed(tr.person.id, ms) && legAt(tr, Math.min(ms, knownUntil(tr.person.id)))?.place === place).map((tr) => tr.person);
}

function PersonRow({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { live } = view.use();
  const names = useNames();
  const w = whereabouts(week, track, ms, live);
  return (
    <li>
      <button className="li" onClick={() => pickPerson(track.person.id)}>
        <Avatar person={track.person} />
        <div>
          <b>{names([track.person])}</b>
          <div className="small soft swap" key={w.line}>{w.line}</div>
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
                <div><b>{r.name ?? t("room.unnamed")}</b><div className="small soft">{platformName(r.platform)}</div></div>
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
  const names = useNames();
  const me = useMe()?.person.id;
  const w = whereabouts(week, track, ms, live);
  const until = knownUntil(track.person.id);
  const here = legAt(track, Math.min(ms, until));
  const legs = known(track).reverse();
  const guess = day === 0 && track.person.id === me ? week.read.guess : null;
  const name = names([track.person]);
  const others = (l: Leg) => week.tracks(day).filter((o) => o !== track && o.legs.some((x) => x.place && x.place === l.place && Math.min(x.to, l.to, until, knownUntil(o.person.id)) - Math.max(x.from, l.from) > 20 * MINUTE)).map((o) => o.person);
  return (
    <>
      <Head mark={<Avatar person={track.person} />} title={name} line={w.line} side={w.age || undefined} />
      {legs.length === 0 && until > startOf(day) && <p className="soft">{t("circle.noMovement")}</p>}
      <ol className="line dayl" style={{ "--h": hue(track.person.id), "--k": "18px" } as CSSProperties}>
        {guess && (
          <li className="will">
            <div className="go">
              <div><span className="tag">{t("tag.guess")}</span> {t("move.guess", { place: week.nameOf(guess.place), time: hourMinute(Date.parse(guess.about)) })}</div>
              <div className="small soft">{guess.why}</div>
            </div>
          </li>
        )}
        {legs.map((l) => {
          const place = l.place ? week.placeOf(l.place) : undefined;
          const with_ = l.kind === "stay" ? others(l) : [];
          const title = legName(week, l, until);
          const detail = parts([spanOf(l, until, placed(track.person.id)), legHow(l), with_.length > 0 && t("move.with", { names: names(with_, true) })]);
          return (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={l === here || undefined}>
              <div className="ev">
                <button className="go" onClick={() => (l.to > startOf(1) || (day === 0 && l === here && live) ? seek(instant()) : showAt(l.kind === "stay" ? (l.from + l.to) / 2 : l.from + (l.to - l.from) * 0.6, l.kind === "stay" ? [l.at] : l.line))}>
                  <div className={l.kind === "trip" ? "soft" : undefined}>{title}</div>
                  <div className="small soft">{detail}</div>
                </button>
                {refers && <button className="ib ask" onClick={() => askAbout(place ? { kind: "place", id: place.id, label: place.name } : { kind: "person", id: track.person.id, label: track.person.name })} aria-label={t("circle.askThis")}>
                  <MessageCircle className="i" aria-hidden="true" />
                </button>}
              </div>
            </li>
          );
        })}
      </ol>
      <div className="acts">
        <Link className="b" to="/people/$id" params={{ id: track.person.id }}>{t("circle.aboutPerson", { name })}</Link>
      </div>
    </>
  );
}

function PlaceView({ week, place }: { week: Week; place: MapPlace }) {
  const ms = useInstant();
  const names = useNames();
  const here = peopleAt(week, place.id, ms);
  const visits = [0, -1, -2, -3].flatMap((day) => {
    const stays = week.tracks(day).flatMap(({ person, legs }) => {
      const until = knownUntil(person.id);
      return legs.filter((l) => l.place === place.id && l.from <= until).map((l) => ({ person, from: l.from, until: Math.min(l.to, until), goes: l.to > until }));
    });
    const groups: { from: number; to: number; until: number; still: boolean; people: Person[] }[] = [];
    for (const { person, from, until, goes } of stays.sort((a, b) => a.from - b.from)) {
      const g = groups.find((x) => from < x.until && until > x.from) ?? groups[groups.push({ from, to: until, until, still: false, people: [] }) - 1]!;
      g.until = Math.max(g.until, until);
      // While one of them may still be there, the visit has no end.
      g.to = goes ? Infinity : Math.max(g.to, until);
      g.still ||= goes && placed(person.id);
      if (!g.people.some((p) => p.id === person.id)) g.people.push(person);
    }
    return groups.reverse().map((g) => ({ ...g, day }));
  });
  const line = usePlaceLine();
  const coming = week.events.filter(({ event }) => event.places.includes(place.id));
  return (
    <>
      <Head mark={<PlaceMark place={place} />} title={place.name} line={line({ ...place, note: null })} />
      {place.note && <p className="said">{place.note}</p>}
      <p className="hereline">
        {here.length > 0 && <Avatars people={here} />}
        <span className={here.length ? undefined : "soft"}>{here.length ? t("place.here", { names: names(here, true) }) : t(allPlaced(ms) ? "place.nobody" : "place.cantSay")}</span>
      </p>
      {coming.length > 0 && (
        <Block title={t("place.next")}>
          <ul className="list">{coming.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
        </Block>
      )}
      <Block title={t("place.thisWeek")}>
        {visits.length === 0 && <p className="soft">{t("place.noVisits")}</p>}
        <ul className="list">
          {visits.map((v) => (
            <li key={v.from}>
              <button className="li" onClick={() => showAt((v.from + v.until) / 2, [place.at])}>
                <div>
                  <b>{v.day ? weekdayOf(v.from, true) : t("circle.today")}</b>
                  <div className="small soft">{spanOf(v, v.until, v.still)}</div>
                </div>
                <Avatars people={v.people} />
              </button>
            </li>
          ))}
        </ul>
      </Block>
      {place.circle && <p className="small soft" style={{ marginTop: 24 }}>{t("place.seenBy", { circle: place.circle })}</p>}
      <div className="acts">
        {refers && <button className="b" onClick={() => askAbout({ kind: "place", id: place.id, label: place.name })}>
          <MessageCircle className="i" aria-hidden="true" />
          {t("circle.askThis")}
        </button>}
      </div>
    </>
  );
}

function DayAhead({ week, day }: { week: Week; day: number }) {
  const events = week.events.filter((c) => c.day === day);
  return (
    <>
      <h2>{weekdayOf(startOf(day), true)}</h2>
      {events.length === 0 && <p className="soft" style={{ marginTop: 8 }}>{t("circle.nothingAhead")}</p>}
      <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
    </>
  );
}
