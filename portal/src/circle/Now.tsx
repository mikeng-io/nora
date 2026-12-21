import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { demo } from "../api/demo";
import type { LngLat } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs } from "../now";
import { Avatar, useNames } from "../shell/people";
import { CityPicture } from "./CityPicture";
import { lostSince, useWeek } from "./data";
import { liveAt } from "./movement";
import { whereabouts } from "./words";

/** The small map in the frame and who is where now; both open Circle. */
export function NowMap({ map }: { map: boolean }) {
  const week = useWeek();
  const names = useNames();
  const down = demo.locationDown.use();
  const positions = useQuery(q.positions).data?.payload?.items ?? [];
  const me = useQuery(q.me).data?.payload?.person.id;
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const timer = setInterval(() => setNow(nowMs()), 1000);
    return () => clearInterval(timer);
  }, []);
  const people = week && !down ? week.tracks(0).flatMap((tr) => {
    const l = liveAt(tr, now, lostSince(tr.person.id));
    return l ? [{ person: tr.person, at: l.at, key: tr.person.id }] : [];
  }) : [];
  const near = useSteady(people.map((p) => p.at));
  const hidden = positions.filter((p) => p.sharing === "not_sharing");
  if (!week) return null;
  return (
    <>
      <h2 className="rl">{t("frame.now")}</h2>
      {map && (
        <Link to="/circle" className="mini" aria-label={t("frame.openMap")}>
          <CityPicture points={near.length ? near : week.read.places.map((p) => p.at)} marks={people} closest={14.6} margin={34} />
        </Link>
      )}
      <div className="now">
        {week.tracks(0).filter((tr) => tr.person.id !== me).map((tr) => {
          const w = whereabouts(week, tr, now, true);
          return (
            <Link key={tr.person.id} to="/circle" search={{ who: tr.person.id }}>
              <Avatar person={tr.person} />
              <span>
                <b>{names([tr.person])}</b>
                <span className="soft swap" key={down ? "down" : w.line}>{down ? t("circle.cantCheck") : w.line}</span>
              </span>
            </Link>
          );
        })}
        {hidden.map((p) => (
          <Link key={p.person_id} to="/people/$id" params={{ id: p.person_id }}>
            <Avatar person={{ id: p.person_id, name: p.name }} />
            <span><b>{p.name}</b><span className="soft">{t("circle.notSharing")}</span></span>
          </Link>
        ))}
      </div>
    </>
  );
}

/** The points to frame, kept until someone leaves the picture, so it is not taken again at every step. */
function useSteady(points: LngLat[]): LngLat[] {
  const [held, setHeld] = useState(points);
  const inside = (p: LngLat) => [0, 1].every((i) => {
    const line = held.map((h) => h[i]!);
    return p[i]! > Math.min(...line) - 0.002 && p[i]! < Math.max(...line) + 0.002;
  });
  const left = points.length !== held.length || !points.every(inside);
  useEffect(() => { if (left) setHeld(points); });
  return held;
}
