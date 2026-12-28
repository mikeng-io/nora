import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { CSSProperties } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { signal } from "../circle/signal";
import { listed, parts, t, type MessageKey } from "../i18n";
import { OneOf } from "../shell/OneOf";
import { Avatar, useNames } from "../shell/people";
import { store } from "../shell/store";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { dayLabel, dayOfDate, duration, onDay, weekdayOf } from "../time";

type Read = Schemas["Statistics"];
type Kind = "home" | "away" | "travel";
const KINDS: { kind: Kind; name: MessageKey; of: (d: Pick<Read, "home_seconds" | "away_seconds" | "travel_seconds">) => number | null }[] = [
  { kind: "home", name: "stat.home", of: (d) => d.home_seconds },
  { kind: "away", name: "stat.away", of: (d) => d.away_seconds },
  { kind: "travel", name: "stat.travel", of: (d) => d.travel_seconds },
];
/** Where no home is known, a stay may have been at it, so it is not said that somebody was out. */
const nameOf = (name: MessageKey, read: Read) => t(name === "stat.away" && read.home_seconds === null ? "stat.somewhere" : name);
const DAY_SECONDS = 86_400;
/** How many days are summed, the same on every page while it is open. */
const span = store<7 | 30>(7);

/** A sum over days in hours, for days would be read as dates; under ten hours to the minute. */
const long = (seconds: number) => (seconds >= 36_000 ? t("length.hoursShort", { hours: Math.round(seconds / 3600) }) : duration(seconds * 1000));

/** How somebody spent their last days, over what of it the viewer may see. */
export function Statistics({ person }: { person: string }) {
  const days = span.use(), read = useQuery(q.statistics(person, days));
  const found = read.data?.payload?.items[0];
  // A build whose Nora does not serve it says nothing of it, and neither does somebody of whom nothing was seen.
  if (read.error instanceof Unserved || (read.data && !found && days === 7)) return null;
  return (
    <section className="blk stat">
      <div className="stat-top">
        <h2>{t("stat.title")}</h2>
        <OneOf label={t("stat.span")} value={String(days)} onChoose={(n) => span.set(n === "30" ? 30 : 7)} items={[7, 30].map((n) => ({ value: String(n), label: t("stat.days", { count: n }) }))} />
      </div>
      <ReadNotice error={read.error} what={t("stat.title")} />
      {read.isPending && <Waiting what={t("stat.title")} many={4} />}
      {read.data && !found && <p className="soft">{t("circle.noMovement")}</p>}
      {found && <Figures key={days} read={found} />}
      {read.data?.payload?.complete === false && <p className="small soft">{partlyLine(found)}</p>}
    </section>
  );
}

/** Names the days with no record when the span could only be read in part. */
function partlyLine(read: Read | undefined): string {
  const missing = read?.days.filter((d) => (d.home_seconds ?? 0) + d.away_seconds + d.travel_seconds === 0) ?? [];
  if (!missing.length) return t("stat.partly");
  if (missing.length > 5) return t("stat.partlyMany", { count: missing.length });
  return t("stat.partlyDays", { days: listed(missing.map((d) => dayLabel(onDay(dayOfDate(d.date), 720)))) });
}

function Figures({ read }: { read: Read }) {
  const names = useNames(), week = useWeek();
  const kinds = KINDS.filter(({ kind, of }) => (kind === "travel" ? read.trips > 0 : (of(read) ?? 0) > 0));
  const called = (p: Schemas["PlaceRef"]) => (p.id && week.placeOf(p.id)?.name) || p.name;
  const most = read.places[0]?.seconds ?? 1;
  // The hours are told of where they are now, and of no other place.
  const newest = signal.use().heard.get(read.person.id), now = newest && week.placeNow(newest);
  const here = now && read.places.find(({ place }) => (place.id ?? place.name) === (now.id ?? now.name)), home = here?.place.kind === "home";
  const label = (d: Read["days"][number], on: number) => parts([dayLabel(on), ...kinds.map(({ name, of }) => { const s = of(d); return s ? `${nameOf(name, read)} ${long(s)}` : null; })]);
  return (
    <>
      <ol className="stat-days" style={{ "--n": read.days.length } as CSSProperties}>
        {read.days.map((d, i) => {
          const on = onDay(dayOfDate(d.date), 720), named = read.days.length <= 7 || (read.days.length - 1 - i) % 7 === 0;
          return (
            <li key={d.date} title={label(d, on)}>
              <span className="sr">{label(d, on)}</span>
              <span className="col" aria-hidden="true">
                {kinds.map(({ kind, of }) => (of(d) ?? 0) > 0 && <i key={kind} className={kind} style={{ flexGrow: of(d)! }} />)}
                <i style={{ flexGrow: Math.max(0, DAY_SECONDS - kinds.reduce((sum, { of }) => sum + (of(d) ?? 0), 0)) }} />
              </span>
              <small aria-hidden="true">{named && (read.days.length <= 7 ? weekdayOf(on) : Number(d.date.slice(-2)))}</small>
            </li>
          );
        })}
      </ol>
      <ul className="stat-key">
        {kinds.map(({ kind, name, of }) => <li key={kind}><i className={kind} /><span>{nameOf(name, read)}</span><b>{long(of(read)!)}</b></li>)}
      </ul>
      {read.places.length > 0 && (
        <>
          <h3>{t("stat.places")}</h3>
          <ol className="stat-bars">
            {read.places.map((p) => {
              const body = (
                <>
                  <span>{called(p.place)}</span>
                  <b>{long(p.seconds)}</b>
                  <i style={{ width: `${Math.max(1, (p.seconds / most) * 100)}%` }} />
                </>
              );
              return (
                <li key={p.place.id ?? p.place.name}>
                  {p.place.id && week.placeOf(p.place.id)
                    ? <Link className="stat-bar" to="/circle" search={{ place: p.place.id }}>{body}</Link>
                    : <div className="stat-bar">{body}</div>}
                </li>
              );
            })}
          </ol>
        </>
      )}
      <dl className="stat-facts">
        {read.trips > 0 && <Fact name={t("stat.trips")} value={String(read.trips)} />}
        {read.longest && <Fact name={t("stat.longest")} value={duration(Date.parse(read.longest.until) - Date.parse(read.longest.since))} of={read.longest.place ? called(read.longest.place) : undefined} />}
        {here?.departure && home && <Fact name={t("stat.leaves", { place: called(here.place) })} value={here.departure} />}
        {here?.arrival && <Fact name={t(home ? "stat.back" : "stat.arrives", { place: called(here.place) })} value={here.arrival} />}
        {here?.departure && !home && <Fact name={t("stat.leaves", { place: called(here.place) })} value={here.departure} />}
      </dl>
      {read.company.length > 0 && (
        <>
          <h3>{t("stat.company")}</h3>
          <ul className="stat-with">
            {read.company.map(({ person, seconds }) => { const who = { id: person.id, name: names([{ id: person.id, name: person.name ?? "" }]) }; return <li key={person.id}><Avatar person={who} /><span>{who.name}</span><b>{long(seconds)}</b></li>; })}
          </ul>
        </>
      )}
    </>
  );
}

const Fact = ({ name, value, of }: { name: string; value: string; of?: string }) => <div><dt>{name}</dt><dd>{value}{of && <small>{of}</small>}</dd></div>;
