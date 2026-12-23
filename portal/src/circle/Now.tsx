import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { Unserved } from "../api/client";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { t } from "../i18n";
import { nowMs } from "../now";
import { Avatar, useNames } from "../shell/people";
import { CityPicture } from "./CityPicture";
import { useWeek } from "./data";
import { signal, usePeople, whereNow } from "./signal";
import { useWhereNow, whereabouts } from "./words";
import { useMe } from "../shell/session";

/** The small map in the frame and who is where now; both open Circle. Without the `map` it stands beside Circle itself, which says what cannot be read. */
export function NowMap({ map }: { map: boolean }) {
  const week = useWeek();
  const { people: all, error } = usePeople();
  const names = useNames();
  signal.use();
  const where = useWhereNow();
  const me = useMe()?.person.id;
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const timer = setInterval(() => setNow(nowMs()), 1000);
    return () => clearInterval(timer);
  }, []);
  // Nor does the menu complain on every page of what no route serves.
  if (!all && error && (!map || error instanceof Unserved)) return null;
  if (!all) return <><h2 className="rl">{t("frame.now")}</h2>{error ? <ReadNotice error={error} what={t("read.whereabouts")} /> : <Waiting what={t("read.whereabouts")} />}</>;
  const tracks = week.tracks(0);
  const people = tracks.flatMap((tr) => {
    const l = whereNow(tr, now);
    return l ? [{ person: tr.person, at: l.at, key: tr.person.id }] : [];
  });
  const others = all.filter((p) => p.sharing !== "sharing");
  const points = people.length ? people.map((p) => p.at) : week.read.places.map((p) => p.at);
  if (!all.length && !points.length) return null;
  return (
    <>
      <h2 className="rl">{t("frame.now")}</h2>
      {map && points.length > 0 && (
        <Link to="/circle" className="mini" aria-label={t("frame.openMap")}>
          <CityPicture points={points} marks={people} closest={14.6} margin={34} still />
        </Link>
      )}
      <div className="now">
        {tracks.filter((tr) => tr.person.id !== me).map((tr) => {
          const w = whereabouts(week, tr, now, true);
          return (
            <Link key={tr.person.id} to="/circle" search={{ who: tr.person.id }}>
              <Avatar person={tr.person} />
              <span>
                <span className="aged"><b>{names([tr.person])}</b><span className="soft">{w.age}</span></span>
                <span className="soft swap" key={w.line}>{w.line}</span>
              </span>
            </Link>
          );
        })}
        {others.map(({ person }) => (
          <Link key={person.id} to="/people/$id" params={{ id: person.id }}>
            <Avatar person={person} />
            <span><b>{names([person])}</b><span className="soft">{where(person.id, now)}</span></span>
          </Link>
        ))}
      </div>
    </>
  );
}
