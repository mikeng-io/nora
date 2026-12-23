import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { q } from "../api/queries";
import { Unserved } from "../api/client";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { t } from "../i18n";
import { nowMs } from "../now";
import { Avatar, useNames } from "../shell/people";
import { CityPicture } from "./CityPicture";
import { useWeek } from "./data";
import { signal, whereNow } from "./signal";
import { useWhereNow } from "./words";
import { useMe } from "../shell/session";

/** The small map in the frame and who is where now; both open Circle. */
export function NowMap({ map }: { map: boolean }) {
  const week = useWeek(), read = useQuery(q.week);
  const names = useNames();
  signal.use();
  const where = useWhereNow();
  const positions = useQuery(q.positions).data?.payload?.items ?? [];
  const me = useMe()?.person.id;
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const timer = setInterval(() => setNow(nowMs()), 1000);
    return () => clearInterval(timer);
  }, []);
  const tracks = week?.tracks(0) ?? [];
  const people = tracks.flatMap((tr) => {
    const l = whereNow(tr, now);
    return l ? [{ person: tr.person, at: l.at, key: tr.person.id }] : [];
  });
  const near = people.map((p) => p.at);
  const others = positions.filter((p) => !tracks.some((tr) => tr.person.id === p.person_id));
  if (read.isPending) return <><h2 className="rl">{t("frame.now")}</h2><Waiting what={t("read.whereabouts")} /></>;
  // The frame is on every page, so it does not complain there of what no route serves yet.
  if (!week) return read.error && !(read.error instanceof Unserved) ? <><h2 className="rl">{t("frame.now")}</h2><ReadNotice error={read.error} what={t("read.whereabouts")} /></> : null;
  return (
    <>
      <h2 className="rl">{t("frame.now")}</h2>
      {map && (
        <Link to="/circle" className="mini" aria-label={t("frame.openMap")}>
          <CityPicture points={near.length ? near : week.read.places.map((p) => p.at)} marks={people} closest={14.6} margin={34} still />
        </Link>
      )}
      <div className="now">
        {tracks.filter((tr) => tr.person.id !== me).map((tr) => {
          const line = where(tr.person.id, now);
          return (
            <Link key={tr.person.id} to="/circle" search={{ who: tr.person.id }}>
              <Avatar person={tr.person} />
              <span>
                <b>{names([tr.person])}</b>
                <span className="soft swap" key={line}>{line}</span>
              </span>
            </Link>
          );
        })}
        {others.map((p) => (
          <Link key={p.person_id} to="/people/$id" params={{ id: p.person_id }}>
            <Avatar person={{ id: p.person_id, name: p.name }} />
            <span><b>{p.name}</b><span className="soft">{where(p.person_id, now)}</span></span>
          </Link>
        ))}
      </div>
    </>
  );
}
