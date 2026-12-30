import { Link } from "@tanstack/react-router";
import { MessageCircle } from "lucide-react";
import { lazy, type CSSProperties } from "react";
import { askAbout } from "../conversation/state";
import { parts, t } from "../i18n";
import { StatisticsComing } from "../people/StatisticsComing";
import { Late } from "../shell/Late";
import { Avatar, hue, useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { known, knownTogether, type Week } from "./data";
import { instant, pickPerson, seek, showAt, startOf, useInstant, view } from "./moment";
import { legAt, type Leg, type Track } from "./movement";
import { Partly, toMap, Unread, UnservedMapParts } from "./panelShared";
import { Head, WhereToCome } from "./parts";
import { knownUntil, signal } from "./signal";
import { guessesOf, legName, spanOf, whereabouts } from "./words";

const Statistics = lazy(() => import("../people/Statistics").then((m) => ({ default: m.Statistics })));

export function PersonRow({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { live } = view.use();
  signal.use();
  const names = useNames();
  const w = whereabouts(week, track, ms, live);
  return (
    <li>
      <button className="li" data-row={track.person.id} onClick={() => pickPerson(track.person.id)}>
        <Avatar person={track.person} />
        <div>
          <b>{names([track.person])}</b>
          <div className="small soft swap" key={w.line}>{w.line || <WhereToCome />}</div>
        </div>
        <span className="small soft">{w.age}</span>
      </button>
    </li>
  );
}

export function PersonDay({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { day, live } = view.use();
  signal.use();
  const names = useNames();
  const w = whereabouts(week, track, ms, live);
  const until = knownUntil(track.person.id);
  const { part } = week.day(day);
  const legs = known(track).reverse();
  const here = legAt(track, Math.min(ms, until));
  const name = names([track.person]), id = track.person.id;
  const met = knownTogether(week.day(day)).filter((g) => g.people.some((p) => p.id === id));
  const others = (l: Leg) => [...new Map(met.filter((g) => Math.min(g.to, g.until, l.to) > Math.max(g.from, l.from)).flatMap((g) => g.people).filter((p) => p.id !== id).map((p) => [p.id, p])).values()];
  return (
    <>
      <Head mark={<Avatar person={track.person} />} title={name} line={w.line} side={w.age || undefined} />
      <Unread week={week} days={[day]} />
      {part === "waits" && <Waiting what={t("read.theDay")} many={3} />}
      <Partly week={week} day={day} />
      {!live && part === "unserved" && <UnservedMapParts week={week} />}
      {part === "whole" && legs.length === 0 && until > startOf(day) && <p className="soft dayword">{t("circle.noMovement")}</p>}
      {legs.length > 0 && <ol className="line dayl" style={{ "--h": hue(track.person.id), "--k": "18px" } as CSSProperties}>
        {legs.map((l) => {
          const place = l.place ? week.placeOf(l.place) : undefined;
          const with_ = l.kind === "stay" ? others(l) : [];
          const title = legName(week, l, until);
          const detail = parts([spanOf(l, until, [id]), with_.length > 0 && t("move.with", { names: names(with_, true) })]);
          const show = () => (l === here && live ? seek(instant()) : showAt((l.from + Math.min(l.to, until)) / 2, l.kind === "stay" ? [l.at] : l.ways.flatMap((w) => w.line)));
          return (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={l === here || undefined}>
              <div className="ev">
                <button className="go" onClick={(e) => (show(), toMap(e.currentTarget))}>
                  <div className={l.kind === "trip" ? "soft" : undefined}>{title}</div>
                  <div className="small soft">{detail}</div>
                  {guessesOf(l, until).map((guess) => <div key={guess} className="small soft">{guess}</div>)}
                </button>
                <button className="ib ask" onClick={() => askAbout(place?.unit_primary ? { kind: "place", id: place.id, label: place.name } : { kind: "person", id: track.person.id, label: track.person.name })} aria-label={t("circle.askThis")}>
                  <MessageCircle className="i" aria-hidden="true" />
                </button>
              </div>
            </li>
          );
        })}
      </ol>}
      {day === 0 && <Late meanwhile={<StatisticsComing person={id} />}><Statistics person={id} /></Late>}
      <div className="acts">
        <Link className="b" to="/people/$id" params={{ id: track.person.id }}>{t("circle.aboutPerson", { name })}</Link>
      </div>
    </>
  );
}
