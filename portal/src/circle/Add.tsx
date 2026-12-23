import { useQuery, useQueryClient } from "@tanstack/react-query";
import { SegmentedControl } from "glisse";
import { useEffect, useRef, useState } from "react";
import type { Place } from "../api/managed";
import type { MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { talk } from "../conversation/state";
import { listed, t } from "../i18n";
import { useAct } from "../shell/act";
import { Select } from "../shell/Select";
import { Waiting } from "../shell/states";
import { Avatar, platformName, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { hours, Length, type Minutes } from "../thread/Length";
import { unitsOf } from "../threads/data";
import { group, pick } from "../threads/group";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { minuteOf, weekdayOf, writtenDay } from "../time";
import { beginsAt, type Week } from "./data";
import { aimed, change, dateOf, dayOf, pickPlace, showEveryone, spot as pin, startOf, undrawn } from "./moment";
import { titleOf } from "./Events";
import { metres } from "./movement";
import { NAME, NOTE, groupOf, plain, REFUSED } from "./parts";

/** Whether a place may be named to a room: its group sees it, or the room's own circle keeps it. */
const knownTo = (room: { id: string; unit: string } | undefined) => (p: MapPlace) => !!room && (p.unit === room.unit || p.room?.id === room.id);
type Room = { id: string; unit: string; name?: string | null; platform: string };
/** A room by its name. Where another has the same one, also its server if they may know that, else its platform, else the rooms of its group: whatever tells the two apart. */
function called(room: Room, rooms: Room[], managed: Place[]) {
  const plainly = (r: Room) => r.name ?? t("room.unnamed"), name = plainly(room);
  const twins = rooms.filter((r) => r.id !== room.id && plainly(r) === name);
  if (!twins.length) return name;
  const server = (r: Room) => managed.find((p) => p.kind === "space" && p.id === managed.find((one) => one.id === r.id)?.parent)?.name;
  const beside = (r: Room) => listed(rooms.filter((one) => one.unit === r.unit && one.name && one.name !== name).map((one) => one.name!));
  const alone = (of: (r: Room) => string | null | undefined) => { const mine = of(room); return mine && twins.every((r) => of(r) !== mine) ? mine : null; };
  const place = alone(server) ?? alone((r) => platformName(r.platform)), group = alone(beside);
  return place ? t("manage.roomIn", { room: name, place }) : group ? t("add.roomAmong", { room: name, rooms: group }) : name;
}
/** How near the pin a known place must be for an event to be at that place. */
const NEAR = 70;

/** Put an event or a place on the map: the pin stays in the middle and the city moves under it. */
export function Add({ week, kind }: { week: Week; kind: "event" | "place" }) {
  const spotted = pin.use(), noMap = undrawn.use(), at = noMap ? null : spotted;
  const names = useNames();
  const me = useMe()?.person.id;
  // Where it is asked is seen by everybody there, so the room that was shown is never changed for another by itself.
  const inRooms = useQuery(q.rooms).data, rooms = inRooms?.payload?.items ?? [];
  const [chosen, setChosen] = useState<string | null>(null), opened = useRef<string | null>(null);
  opened.current ??= rooms[0]?.id ?? null;
  const asksIn = chosen ?? opened.current, room = rooms.find((r) => r.id === asksIn), roomGone = !!inRooms && !!asksIn && !room;
  const managed = useQuery(q.places).data?.payload?.items ?? [], roomName = (r: Room) => called(r, rooms, managed);
  const members = useQuery({ ...q.roomPeople(room?.id ?? ""), enabled: !!room });
  const people = (members.data?.payload?.items ?? []).filter((p) => p.id !== me);
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [spoken, setSpoken] = useState("");
  const [day, setDay] = useState(1);
  const [time, setTime] = useState<Minutes>([19 * 60, 21 * 60]);
  const [left, setLeft] = useState<string[]>([]);
  const [told, setTold] = useState(false);
  // Only a group whose member they are takes a place of theirs. None is known while the rooms are read again, and the one that was shown is never changed for another by itself.
  const inThem = useQuery({ ...q.roomsWith(me ?? ""), enabled: kind === "place" && !!me });
  const groups = inThem.data && unitsOf((inThem.data.payload?.items ?? []).map((r) => ({ ...r, name: r.name ?? t("room.unnamed") })));
  const [picked, setPicked] = useState<string | null>(null), first = useRef<string | null>(null);
  first.current ??= (groups && pick(groups, null, group.get())?.id) ?? null;
  const unit = groups?.find((u) => u.id === (picked ?? first.current)), gone = !!groups?.length && !unit;
  const { act, busy, failure } = useAct(REFUSED);
  // What is asked for in a room names no place that only another circle knows.
  const places = kind === "event" ? week.read.places.filter(knownTo(room)) : week.read.places;
  const near = at && nearest(places, at);
  // An event is told in words, so where no place is known to tell it by, or no map to point on, there is no pin to ask for.
  const pinned = kind === "place" || (places.length > 0 && !noMap);
  const known = near && near.away < NEAR ? near.place : null;
  // The map draws the pin for as long as it is asked for here.
  const aims = pinned && !told;
  useEffect(() => { aimed.set(aims); return () => aimed.set(false); }, [aims]);
  const kinds = (["event", "place"] as const).filter((k) => k === "event" || week.places !== "unserved");

  const save = async () => {
    if ((pinned && !at) || !plain(name)) return;
    if (kind === "place") {
      if (unit && at) await act(async (person) => {
        const saved = await submit("/v1/intake/operations", person, { kind: "save_place", unit: unit.id, name: plain(name), note: plain(note) || null, radius_m: null, coordinate: { latitude: at[1], longitude: at[0] } });
        if (saved.outcome === "complete") {
          await client.invalidateQueries({ queryKey: q.mapPlaces.queryKey });
          const id = saved.payload?.subject;
          // Saved it is, though the places may not be readable at this moment.
          if (id && client.getQueryData(q.mapPlaces.queryKey)?.payload?.items.some((p) => p.id === id)) pickPlace(id);
          else showEveryone();
        } else if (saved.reason === "no_such_unit") void client.invalidateQueries({ queryKey: q.rooms.queryKey });
        return saved;
      });
    } else if (room) {
      const asked = people.filter((p) => !left.includes(p.id));
      // She is told in words alone, and cannot see the pin: a place with no name is what the person calls it and how far it is from one that has.
      const words = spoken.trim();
      const where = known ? t("add.whereAt", { place: known.name }) : near ? t("add.whereWords", { where: words, place: near.place.name, distance: distance(near.away) }) : t("add.whereAt", { place: words });
      const text = t(asked.length ? "add.message" : "add.messageAlone", { title: name.trim(), day: writtenDay(dateOf(day), true), from: hours(time[0]), to: hours(time[1]), where, room: roomName(room), names: names(asked, true) });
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
      {kinds.length > 1 && <SegmentedControl aria-label={t("add.title")} value={kind} onValueChange={(k) => change({ adding: k as typeof kind })} items={kinds.map((k) => ({ value: k, label: t(`add.${k}`) }))} />}
      {pinned && <>
        {noMap ? <p className="small" role="status">{t("add.needsMap")}</p> : <p className="small soft">{t("add.how")}</p>}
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
      {kind === "event" && roomGone && <p className="small danger" role="alert">{t("add.roomGone")}</p>}
      {kind === "event" && rooms.length > (roomGone ? 0 : 1) && (
        <div className="field">
          <label htmlFor="add-room">{t("add.room")}</label>
          <Select id="add-room" value={room?.id ?? ""} onChange={(e) => setChosen(e.target.value)}>
            {!room && <option value="" disabled>{t("add.chooseRoom")}</option>}
            {rooms.map((r) => <option key={r.id} value={r.id}>{roomName(r)}</option>)}
          </Select>
        </div>
      )}
      {kind === "place" ? (
        <>
          <div className="field">
            <label htmlFor="add-note">{t("add.note")}</label>
            <input id="add-note" className="input" value={note} maxLength={NOTE} onChange={(e) => setNote(e.target.value)} autoComplete="off" />
          </div>
          {gone && <p className="small danger" role="alert">{t("add.groupGone")}</p>}
          {groups && (gone || groups.length > 1) && (
            <div className="field">
              <label htmlFor="add-group">{t("add.group")}</label>
              <Select id="add-group" value={unit?.id ?? ""} onChange={(e) => setPicked(e.target.value)}>
                {!unit && <option value="" disabled>{t("add.chooseGroup")}</option>}
                {groups.map((u) => <option key={u.id} value={u.id}>{listed(u.rooms)}</option>)}
              </Select>
            </div>
          )}
          <ReadNotice error={inThem.error} what={t("read.rooms")} />
        </>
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
          {!roomGone && <div className="field" role="group" aria-labelledby="add-who">
            <span id="add-who" className="lab">{t("add.invite")}</span>
            <Held read={members} what={t("read.people")}>{() => <div className="quickopts">
              {people.map((p) => {
                const asked = !left.includes(p.id);
                return (
                  <button key={p.id} type="button" className="chip who1" aria-pressed={asked} onClick={() => setLeft(asked ? [...left, p.id] : left.filter((id) => id !== p.id))}>
                    <Avatar person={p} />
                    {names([p])}
                  </button>
                );
              })}
            </div>}</Held>
          </div>}
        </>
      )}
      {kind === "event" ? <p className="small soft">{t("add.eventNote")}</p> : unit ? <p className="small">{t("add.placeNote", { group: groupOf(unit.rooms) })}</p> : !groups ? !inThem.error && <Waiting what={t("read.rooms")} many={1} /> : !groups.length && <p className="small soft">{t("add.noGroup")}</p>}
      {failure}
      <div className="quickopts">
        {(kind === "event" || !groups || groups.length > 0) && <button className="b pri" disabled={busy || (pinned && !at) || !(kind === "place" ? unit : room)}>{t(kind === "event" ? "add.saveEvent" : "add.savePlace")}</button>}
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
