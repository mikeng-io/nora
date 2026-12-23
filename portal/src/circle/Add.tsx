import { useQuery, useQueryClient } from "@tanstack/react-query";
import { SegmentedControl } from "glisse";
import { useState } from "react";
import { proposed, type MapPlace } from "../api/proposed";
import { sampled } from "../api/demo";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { talk } from "../conversation/state";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { Select } from "../shell/Select";
import { Avatar, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { hours, Length, type Minutes } from "../thread/Length";
import { Held } from "../threads/ReadNotice";
import { minuteOf, weekdayOf, writtenDay } from "../time";
import { beginsAt, type Week } from "./data";
import { change, dateOf, dayOf, pickPlace, showEveryone, spot as pin, startOf } from "./moment";
import { titleOf } from "./Events";
import { metres } from "./movement";
import { NAME, NOTE } from "./parts";

/** Whether a place may be named to a room: it is public, or the room's own circle keeps it. */
const knownTo = (room: { name: string | null } | undefined) => (p: MapPlace) => p.kind === "public" || (p.circle !== null && p.circle === room?.name);
/** How near the pin a known place must be for an event to be at that place. */
const NEAR = 70;

/** Put an event or a place on the map: the pin stays in the middle and the city moves under it. */
export function Add({ week, kind }: { week: Week; kind: "event" | "place" }) {
  const at = pin.use();
  const names = useNames();
  const me = useMe()?.person.id;
  const rooms = useQuery(q.rooms).data?.payload?.items ?? [];
  const [chosen, setChosen] = useState<string | null>(null);
  const room = rooms.find((r) => r.id === chosen) ?? rooms[0];
  const members = useQuery({ ...q.roomPeople(room?.id ?? ""), enabled: !!room });
  const people = (members.data?.payload ?? []).filter((p) => p.id !== me);
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [spoken, setSpoken] = useState("");
  const [day, setDay] = useState(1);
  const [time, setTime] = useState<Minutes>([19 * 60, 21 * 60]);
  const [left, setLeft] = useState<string[]>([]);
  const [told, setTold] = useState(false);
  const { act, busy, failure } = useAct();
  // What is asked for in a room names no place that only another circle knows.
  const places = kind === "event" ? week.read.places.filter(knownTo(room)) : week.read.places;
  const near = at && nearest(places, at);
  // An event is told in words, so where no place is known to tell it by, the pin would change nothing.
  const pinned = kind === "place" || places.length > 0;
  const known = near && near.away < NEAR ? near.place : null;

  const save = async () => {
    if ((pinned && !at) || !room || !name.trim()) return;
    if (kind === "place") {
      if (!at) return;
      await act(async () => {
        const saved = await proposed.addPlace({ name: name.trim(), note: note.trim(), at, room: room.id });
        if (saved.outcome === "complete") {
          await client.invalidateQueries({ queryKey: q.mapPlaces.queryKey });
          pickPlace(saved.id);
        }
        return saved;
      });
    } else {
      const asked = people.filter((p) => !left.includes(p.id));
      // She is told in words alone, and cannot see the pin: a place with no name is what the person calls it and how far it is from one that has.
      const words = spoken.trim();
      const where = known ? t("add.whereAt", { place: known.name }) : near ? t("add.whereWords", { where: words, place: near.place.name, distance: distance(near.away) }) : t("add.whereAt", { place: words });
      const text = t(asked.length ? "add.message" : "add.messageAlone", { title: name.trim(), day: writtenDay(dateOf(day), true), from: hours(time[0]), to: hours(time[1]), where, room: room.name ?? t("room.unnamed"), names: names(asked, true) });
      setTold(await act((person) => submit("/v1/intake/operations", person, { kind: "message", text, reply_to: null, about: null })));
      void client.invalidateQueries({ queryKey: q.portalLines.queryKey });
    }
  };

  if (told) {
    return (
      <div className="addf swap" role="status">
        <h2>{t("add.told")}</h2>
        <p className="soft">{t("add.toldNote")}</p>
        <div className="quickopts">
          <button className="b pri" onClick={() => (showEveryone(), talk.open.set(true))}>{t("add.toTalk")}</button>
          <button className="b q" onClick={showEveryone}>{t("add.toMap")}</button>
        </div>
      </div>
    );
  }
  return (
    <form className="addf" onSubmit={(e) => (e.preventDefault(), void save())}>
      <h2 tabIndex={-1}>{t("add.title")}</h2>
      {sampled && <SegmentedControl aria-label={t("add.title")} value={kind} onValueChange={(k) => change({ adding: k as typeof kind })} items={(["event", "place"] as const).map((k) => ({ value: k, label: t(`add.${k}`) }))} />}
      {pinned && <>
        <p className="small soft">{t("add.how")}</p>
        <p className="small swap" key={known?.id ?? near?.place.id ?? "none"}>
          {known ? t(kind === "event" ? "add.at" : "add.already", { place: known.name }) : near ? t("add.near", { place: near.place.name, distance: distance(near.away) }) : ""}
        </p>
      </>}
      <div className="field">
        <label htmlFor="add-name">{t(kind === "event" ? "add.what" : "add.name")}</label>
        <input id="add-name" className="input" value={name} maxLength={NAME} onChange={(e) => setName(e.target.value)} autoComplete="off" required />
      </div>
      {kind === "event" && !known && (
        <div className="field">
          <label htmlFor="add-where">{t("add.where")}</label>
          <input id="add-where" className="input" value={spoken} maxLength={NAME} onChange={(e) => setSpoken(e.target.value)} autoComplete="off" required />
        </div>
      )}
      {rooms.length > 1 && (
        <div className="field">
          <label htmlFor="add-room">{t("add.room")}</label>
          <Select id="add-room" value={room?.id} onChange={(e) => setChosen(e.target.value)}>
            {rooms.map((r) => <option key={r.id} value={r.id}>{r.name ?? t("room.unnamed")}</option>)}
          </Select>
        </div>
      )}
      {kind === "place" ? (
        <div className="field">
          <label htmlFor="add-note">{t("add.note")}</label>
          <input id="add-note" className="input" value={note} maxLength={NOTE} onChange={(e) => setNote(e.target.value)} autoComplete="off" />
        </div>
      ) : (
        <>
          <div className="field">
            <label htmlFor="add-day">{t("add.day")}</label>
            <Select id="add-day" value={day} onChange={(e) => setDay(Number(e.target.value))}>
              {[0, 1, 2, 3].map((d) => <option key={d} value={d}>{d ? weekdayOf(startOf(d), true) : t("circle.today")}</option>)}
            </Select>
          </div>
          <div className="field">
            <span className="lab">{t("add.time")}</span>
            <Length label={t("add.time")} value={time} onChange={setTime} first={6 * 60} busy={busyOn(week, day)} />
            {met(week, day, time) && <p className="small soft swap">{t("add.met", { what: met(week, day, time)! })}</p>}
          </div>
          <div className="field" role="group" aria-labelledby="add-who">
            <span id="add-who" className="lab">{t("add.invite")}</span>
            <Held read={members} what={t("read.people")}>{() => <div className="quickopts">
              {people.map((p) => {
                const asked = !left.includes(p.id);
                return (
                  <button key={p.id} type="button" className="chip who1" aria-pressed={asked} onClick={() => setLeft(asked ? [...left, p.id] : left.filter((id) => id !== p.id))}>
                    <Avatar person={p} />
                    {p.name}
                  </button>
                );
              })}
            </div>}</Held>
          </div>
        </>
      )}
      <p className="small soft">{t(kind === "event" ? "add.eventNote" : "add.placeNote", { room: room?.name ?? t("room.unnamed") })}</p>
      {failure}
      <div className="quickopts">
        <button className="b pri" disabled={busy || (pinned && !at)}>{t(kind === "event" ? "add.saveEvent" : "add.savePlace")}</button>
        <button type="button" className="b q" onClick={showEveryone}>{t("add.cancel")}</button>
      </div>
    </form>
  );
}

/** Where a time stands on a day: past midnight it is on that day still. */
const minuteOn = (ms: number, day: number) => Math.round(minuteOf(ms)) + (dayOf(ms) - day) * 24 * 60;
/** What the map already has on a day. One known only as in the morning has no time to stand at. */
const busyOn = (week: Week, day: number) => week.events.filter((c) => c.day === day && c.event.from).map((c) => ({
  from: minuteOn(beginsAt(c), day), to: c.event.to ? minuteOn(Date.parse(c.event.to), day) : null, name: titleOf(c.event),
}));
/** What else falls in the time chosen. */
const met = (week: Week, day: number, [from, to]: Minutes) => busyOn(week, day).find((b) => b.from < to && (b.to ?? b.from + 1) > from)?.name ?? null;

function nearest(places: MapPlace[], at: [number, number]): { place: MapPlace; away: number } | null {
  const all = places.map((place) => ({ place, away: metres(place.at, at) }));
  return all.sort((a, b) => a.away - b.away)[0] ?? null;
}

const distance = (m: number) => (m < 950 ? t("add.metres", { count: Math.round(m / 50) * 50 }) : t("add.kilometres", { count: (m / 1000).toFixed(1) }));
