import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { MessageCircle } from "lucide-react";
import { useRef, useState } from "react";
import type { MapPlace, Person } from "../api/types";
import { q } from "../api/queries";
import { submit, type Asked } from "../api/submit";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { nowMs } from "../now";
import { useAct } from "../shell/act";
import { Avatars, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { useMe } from "../shell/session";
import { Waiting } from "../shell/states";
import { placesOf } from "../threads/event";
import { hourMinute, weekdayOf } from "../time";
import { known, useWeek, type Week } from "./data";
import { EventRow } from "./Events";
import { whichPlace } from "./here";
import { pickPlace, showAt, showEveryone, useInstant, view } from "./moment";
import { legAt } from "./movement";
import { failedOf, toMap, Unread } from "./panelShared";
import { Block, Head, NAME, plain, PlaceMark, REFUSED, useGroupName } from "./parts";
import { allPlaced, knownUntil, placed, signal, usePeople } from "./signal";
import { spanOf } from "./words";

/** The days that a place says who came on. */
const LATELY = [0, -1, -2, -3], NO_DAYS: number[] = [];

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

/** Those known to be at a place at a moment. */
export const peopleAt = (week: Week, place: MapPlace, ms: number, day: number, live: boolean): Person[] =>
  week.tracks(day).filter((tr) => whichPlace(week, tr, { ms, day, live }) === place.id).map((tr) => tr.person);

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

export function PlaceView({ place }: { place: MapPlace }) {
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
