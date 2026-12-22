import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { proposed, type MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { Select } from "../shell/Select";
import { Avatar, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { weekdayOf } from "../time";
import type { Week } from "./data";
import { change, pickPlace, showEveryone, spot as pin, startOf } from "./moment";
import { metres } from "./movement";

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
  const people = (useQuery({ ...q.roomPeople(room?.id ?? ""), enabled: !!room }).data?.payload ?? []).filter((p) => p.id !== me);
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [day, setDay] = useState(1);
  const [time, setTime] = useState("19:00");
  const [left, setLeft] = useState<string[]>([]);
  const [told, setTold] = useState(false);
  const { act, busy, failure } = useAct();
  const near = at && nearest(week, at);
  const known = near && near.away < NEAR ? near.place : null;

  const save = async () => {
    if (!at || !room || !name.trim()) return;
    if (kind === "place") {
      await act(async () => {
        const saved = await proposed.addPlace({ name: name.trim(), note: note.trim(), at, room: room.id });
        if (saved.outcome === "complete") pickPlace(saved.id);
        return saved;
      });
    } else {
      const [h, m] = time.split(":").map(Number) as [number, number];
      const from = new Date(startOf(day) + (h * 60 + m) * 60_000).toISOString();
      const asked = people.filter((p) => !left.includes(p.id));
      const where = known ? t("add.whereAt", { place: known.name }) : near ? t("add.whereNear", { place: near.place.name }) : t("add.whereSpot");
      const spot = near ? t("add.nearPlace", { place: near.place.name }) : name.trim();
      const text = t(asked.length ? "add.message" : "add.messageAlone", { title: name.trim(), day: weekdayOf(startOf(day), true), time, where, room: room.name ?? t("room.unnamed"), names: names(asked, true) });
      setTold(await act(() => proposed.addEvent({ text, title: name.trim(), from, at, spot, room: room.id, place: known?.id ?? null, invited: asked.map((p) => p.id) })));
    }
  };

  if (told) {
    return (
      <div className="addf swap" role="status">
        <h2>{t("add.told")}</h2>
        <p className="soft">{t("add.toldNote")}</p>
        <div className="quickopts"><button className="b" onClick={showEveryone}>{t("circle.backToNow")}</button></div>
      </div>
    );
  }
  return (
    <form className="addf" onSubmit={(e) => (e.preventDefault(), void save())}>
      <h2>{t("add.title")}</h2>
      <div className="seg" role="group" aria-label={t("add.title")}>
        {(["event", "place"] as const).map((k) => <button key={k} type="button" aria-pressed={kind === k} onClick={() => change({ adding: k })}>{t(`add.${k}`)}</button>)}
      </div>
      <p className="small soft">{t("add.how")}</p>
      <p className="small swap" key={known?.id ?? near?.place.id ?? "none"}>
        {known ? t(kind === "event" ? "add.at" : "add.already", { place: known.name }) : near ? t("add.near", { place: near.place.name, distance: distance(near.away) }) : ""}
      </p>
      <div className="field">
        <label htmlFor="add-name">{t(kind === "event" ? "add.what" : "add.name")}</label>
        <input id="add-name" className="input" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" required />
      </div>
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
          <input id="add-note" className="input" value={note} onChange={(e) => setNote(e.target.value)} autoComplete="off" />
        </div>
      ) : (
        <>
          <div className="field two">
            <label htmlFor="add-day">{t("add.day")}</label>
            <label htmlFor="add-time">{t("add.time")}</label>
            <Select id="add-day" value={day} onChange={(e) => setDay(Number(e.target.value))}>
              {[0, 1, 2, 3].map((d) => <option key={d} value={d}>{d ? weekdayOf(startOf(d), true) : t("circle.today")}</option>)}
            </Select>
            <input id="add-time" className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} required />
          </div>
          <div className="field" role="group" aria-labelledby="add-who">
            <span id="add-who" className="lab">{t("add.invite")}</span>
            <div className="quickopts">
              {people.map((p) => {
                const asked = !left.includes(p.id);
                return (
                  <button key={p.id} type="button" className="chip who1" aria-pressed={asked} onClick={() => setLeft(asked ? [...left, p.id] : left.filter((id) => id !== p.id))}>
                    <Avatar person={p} />
                    {p.name}
                  </button>
                );
              })}
            </div>
          </div>
        </>
      )}
      <p className="small soft">{t(kind === "event" ? "add.eventNote" : "add.placeNote", { room: room?.name ?? t("room.unnamed") })}</p>
      {failure}
      <div className="quickopts">
        <button className="b pri" disabled={busy || !at}>{t(kind === "event" ? "add.saveEvent" : "add.savePlace")}</button>
        <button type="button" className="b q" onClick={showEveryone}>{t("add.cancel")}</button>
      </div>
    </form>
  );
}

function nearest(week: Week, at: [number, number]): { place: MapPlace; away: number } | null {
  const all = week.read.places.map((place) => ({ place, away: metres(place.at, at) }));
  return all.sort((a, b) => a.away - b.away)[0] ?? null;
}

const distance = (m: number) => (m < 950 ? t("add.metres", { count: Math.round(m / 50) * 50 }) : t("add.kilometres", { count: (m / 1000).toFixed(1) }));
