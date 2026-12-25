import { useState } from "react";
import { Button } from "@portal/ui/button";
import type { Place, Somebody } from "../api/managed";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { allows, given } from "./access";
import { nameOf } from "./Board";
import { useReach } from "./reach";
import { standing, whereIs } from "./there";

/** So many people of one kind are named at first. */
const MANY = 30;

/** Who is in a room, and apart from them who was let in and is not there, or may not be. */
export function RoomPeople({ room, unit, places }: { room: Place; unit: Place; places: Place[] }) {
  const { people, stands, ready, whole, reading, next, error, unlisted, blind } = useReach(unit, places, "");
  const server = places.find((p) => p.id === room.parent && p.kind === "space");
  const all = people.map((who) => ({ who, there: whereIs(who, places, room), letIn: !who.suspended && allows(given(standing(stands, who.id, places, room))) }));
  const there = all.filter((p) => p.there === "there"), absent = all.filter((p) => p.letIn && p.there === "not_there"), unsure = all.filter((p) => p.letIn && p.there === "unknown");
  // Of a list that could not be read nobody is known to be on it, nor not to be.
  const unread = all.length > 0 && all.every((p) => p.there === "unknown");
  if (!ready && !error) return <Waiting what={t("read.people")} many={2} />;
  return (
    <div className="there">
      <ReadNotice error={error ?? unlisted} what={t("read.people")} />
      {!blind && !error && <section>
        <h4>{server ? t("manage.room.thereIn", { server: nameOf(server) }) : t("manage.room.there")}</h4>
        {there.length ? <Names all={there.map((p) => p.who)} /> : <p className="small soft">{t(unread ? "manage.room.unread" : whole ? "manage.room.nobody" : "manage.room.noneYet")}</p>}
      </section>}
      {absent.length > 0 && <section className="soft"><h4>{t("manage.notThere")}</h4><Names all={absent.map((p) => p.who)} /></section>}
      {unsure.length > 0 && <section className="soft"><h4>{t("manage.unsure")}</h4><Names all={unsure.map((p) => p.who)} /></section>}
      {!whole && !error && <Button variant="ghost" size="sm" disabled={reading} onClick={next}>{t("manage.others")}</Button>}
    </div>
  );
}

function Names({ all }: { all: Somebody[] }) {
  const names = useNames(), [more, setMore] = useState(false);
  return (
    <>
      <ul className="names">{(more ? all : all.slice(0, MANY)).map((p) => <li key={p.id}><Avatar person={p} />{names([p])}</li>)}</ul>
      {!more && all.length > MANY && <Button variant="ghost" size="sm" onClick={() => setMore(true)}>{t("room.showAll", { n: all.length })}</Button>}
    </>
  );
}
