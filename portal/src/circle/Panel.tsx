import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Bookmark, ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import { useEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { demo } from "../api/demo";
import type { MapDay, MapPlace, Person } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { nowMs } from "../now";
import { Avatar, Avatars, hue, platformName, useNames } from "../shell/people";
import { clock, hourMinute, weekdayOf } from "../time";
import { known, useWeek, type Week } from "./data";
import { instant, MINUTE, pickPerson, pickPlace, seek, showAt, showEveryone, startOf, useInstant, view } from "./moment";
import { legAt, type Leg, type Track } from "./movement";
import { legHow, legName, spanOf, whereabouts } from "./words";

/** Everything on the map, in words: everyone, or the person, place or day being looked at. */
export function Panel() {
  const week = useWeek();
  const { who, place, day } = view.use();
  const box = useRef<HTMLDivElement>(null);
  const shown = who ?? place ?? (day > 0 ? `day${day}` : "all");
  useEffect(() => { box.current?.scrollTo({ top: 0 }); }, [shown]);
  const track = week?.tracks(day).find((tr) => tr.person.id === who);
  const at = place ? week?.placeOf(place) : undefined;
  return (
    <div className="panel" ref={box}>
      {week && (
        <div className="in swap" key={shown}>
          {track ? <PersonDay week={week} track={track} /> : at ? <PlaceView week={week} place={at} /> : day > 0 ? <DayAhead week={week} day={day} /> : <Everyone week={week} />}
        </div>
      )}
    </div>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="blk">
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function Everyone({ week }: { week: Week }) {
  const { day } = view.use();
  const names = useNames();
  const positions = useQuery(q.positions).data?.payload?.items ?? [];
  const hidden = positions.filter((p) => p.sharing === "not_sharing");
  const d = week.day(day);
  const now = useInstant();
  const together = d?.together.filter((g) => Date.parse(g.from) <= now || day < 0) ?? [];
  const ahead = [0, 1, 2, 3].flatMap((n) => week.day(n)?.coming.map((e) => ({ e, n })) ?? []);
  return (
    <>
      <Block title={t("circle.people")}>
        <ul className="list">
          {week.tracks(day).map((tr) => <PersonRow key={tr.person.id} week={week} track={tr} />)}
          {hidden.map((p) => (
            <li key={p.person_id}>
              <Link className="li" to="/people/$id" params={{ id: p.person_id }}>
                <Avatar person={{ id: p.person_id, name: p.name }} />
                <div><b>{p.name}</b><div className="small soft">{t("circle.notSharing")}</div></div>
              </Link>
            </li>
          ))}
        </ul>
      </Block>
      {together.length > 0 && (
        <Block title={t("circle.together")}>
          <ul className="list">
            {together.map((g) => (
              <li key={g.label}>
                <button className="li" onClick={() => showAt((Date.parse(g.from) + Date.parse(g.to)) / 2, [week.placeOf(g.place)!.at])}>
                  <div>
                    <b>{g.label}</b>
                    <div className="small soft">{t("circle.span", { from: hourMinute(Date.parse(g.from)), to: hourMinute(Date.parse(g.to)) })}</div>
                  </div>
                  <Avatars people={g.people} />
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
      {day === 0 && ahead.length > 0 && (
        <Block title={t("circle.coming")}>
          <ul className="list">{ahead.map(({ e, n }) => <ComingRow key={e.thread} week={week} event={e} day={n} />)}</ul>
        </Block>
      )}
      <Block title={t("circle.places")}>
        <ul className="list">
          {week.read.places.map((p) => {
            const here = peopleAt(week, p.id, now);
            return (
              <li key={p.id}>
                <button className="li" onClick={() => pickPlace(p.id)}>
                  <PlaceMark place={p} />
                  <div>
                    <b>{p.name}</b>
                    <div className="small soft">{here.length ? t("place.here", { names: names(here, true) }) : placeKind(p)}</div>
                  </div>
                  <Avatars people={here} />
                </button>
              </li>
            );
          })}
        </ul>
      </Block>
      <Rooms />
    </>
  );
}

const placeKind = (p: MapPlace) => (p.kind === "saved" && p.circle ? t("circle.savedIn", { circle: p.circle }) : t("circle.publicPlace"));

function PlaceMark({ place }: { place: MapPlace }) {
  return <span className="pm">{place.kind === "saved" ? <Bookmark className="i" aria-hidden="true" /> : <MapPin className="i" aria-hidden="true" />}</span>;
}

function peopleAt(week: Week, place: string, ms: number): Person[] {
  const { day, live } = view.get();
  if (day > 0 || (live && demo.locationDown.get())) return [];
  return week.tracks(day).filter((tr) => legAt(tr, ms)?.place === place).map((tr) => tr.person);
}

function PersonRow({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { live } = view.use();
  const names = useNames();
  const down = demo.locationDown.use() && live;
  const w = whereabouts(week, track, ms, live);
  return (
    <li>
      <button className="li" onClick={() => pickPerson(track.person.id)}>
        <Avatar person={track.person} />
        <div>
          <b>{names([track.person])}</b>
          <div className="small soft swap" key={down ? "down" : w.line}>{down ? t("circle.cantCheck") : w.line}</div>
        </div>
        {!down && <span className="mono soft">{w.age}</span>}
      </button>
    </li>
  );
}

function ComingRow({ week, event, day }: { week: Week; event: MapDay["coming"][number]; day: number }) {
  return (
    <li>
      <Link className="li" to="/threads/$id" params={{ id: event.thread }} viewTransition>
        <div>
          <b>{event.title}</b>
          <div className="small soft">
            <span className="will-t">{event.when ? clock(event.when) : `${weekdayOf(startOf(day), true)} · ${t("circle.morning")}`}</span>
            {" · "}
            {where(week, event)}
          </div>
        </div>
      </Link>
    </li>
  );
}

function where(week: Week, event: MapDay["coming"][number]): string {
  const [a, b] = event.places.map(week.nameOf);
  return b ? t("circle.unsettled", { places: t("circle.or", { a: a!, b }) }) : a ?? "";
}

function Rooms() {
  const rooms = useQuery(q.rooms);
  return (
    <Block title={t("circle.rooms")}>
      <ul className="list">
        {rooms.data?.payload?.items.map((r) => (
          <li key={r.id}>
            <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
              <div><b>{r.name ?? t("room.unnamed")}</b><div className="small soft">{platformName(r.platform)}</div></div>
            </Link>
          </li>
        ))}
      </ul>
    </Block>
  );
}

function Head({ mark, title, line, side }: { mark: ReactNode; title: string; line: string; side?: string }) {
  return (
    <div className="who">
      <button className="ib" onClick={showEveryone} aria-label={t("circle.everyone")}>
        <ChevronLeft className="i" aria-hidden="true" />
      </button>
      {mark}
      <div>
        <h2>{title}</h2>
        <div className="small soft swap" key={line}>{line}</div>
        {side && <div className="mono soft">{side}</div>}
      </div>
    </div>
  );
}

function PersonDay({ week, track }: { week: Week; track: Track }) {
  const ms = useInstant();
  const { day, live } = view.use();
  const names = useNames();
  const me = useQuery(q.me).data?.payload?.person.id;
  const down = demo.locationDown.use() && live;
  const w = whereabouts(week, track, ms, live);
  const here = legAt(track, ms);
  const legs = known(track).reverse();
  const guess = day === 0 && track.person.id === me ? week.read.guess : null;
  const name = names([track.person]);
  const others = (l: Leg) => week.tracks(day).filter((o) => o !== track && o.legs.some((x) => x.place && x.place === l.place && Math.min(x.to, l.to) - Math.max(x.from, l.from) > 20 * MINUTE)).map((o) => o.person);
  return (
    <>
      <Head mark={<Avatar person={track.person} />} title={name} line={down ? t("circle.cantCheck") : w.line} side={down ? undefined : w.age} />
      {legs.length === 0 && <p className="soft">{t("circle.noMovement")}</p>}
      <ol className="line dayl" style={{ "--h": hue(track.person.id), "--k": "18px" } as CSSProperties}>
        {guess && (
          <li className="will">
            <div className="go">
              <div><span className="tag">{t("tag.guess")}</span> {t("move.guess", { place: week.nameOf(guess.place), time: hourMinute(Date.parse(guess.about)) })}</div>
              <div className="small soft">{guess.why}</div>
            </div>
          </li>
        )}
        {legs.map((l) => {
          const with_ = l.kind === "stay" ? others(l) : [];
          const title = legName(week, l);
          const detail = [spanOf(l), legHow(l), with_.length ? t("move.with", { names: names(with_, true) }) : null].filter(Boolean).join(", ");
          return (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={l === here || undefined}>
              <div className="ev">
                <button className="go" onClick={() => (l.to > startOf(1) || (day === 0 && l === here && live) ? seek(instant()) : showAt(l.kind === "stay" ? (l.from + l.to) / 2 : l.from + (l.to - l.from) * 0.6, l.kind === "stay" ? [l.at!] : l.line))}>
                  <div className={l.kind === "trip" ? "soft" : undefined}>{title}</div>
                  <div className="small soft">{detail}</div>
                </button>
                <button className="ib ask" onClick={() => askAbout({ kind: "place", id: `${track.person.id}/${l.from}`, label: `${name}, ${title}, ${spanOf(l)}` })} aria-label={t("circle.askThis")}>
                  <MessageCircle className="i" aria-hidden="true" />
                </button>
              </div>
            </li>
          );
        })}
      </ol>
      <div className="acts">
        <Link className="b" to="/people/$id" params={{ id: track.person.id }}>{t("circle.aboutPerson", { name })}</Link>
      </div>
    </>
  );
}

function PlaceView({ week, place }: { week: Week; place: MapPlace }) {
  const ms = useInstant();
  const names = useNames();
  const here = peopleAt(week, place.id, ms);
  const visits = [0, -1, -2, -3].flatMap((day) => {
    const stays = week.tracks(day).flatMap((tr) => known(tr).filter((l) => l.place === place.id).map((l) => ({ person: tr.person, l })));
    const groups: { from: number; to: number; people: Person[] }[] = [];
    for (const { person, l } of stays.sort((a, b) => a.l.from - b.l.from)) {
      const g = groups.find((x) => l.from < x.to && l.to > x.from);
      if (g) (g.from = Math.min(g.from, l.from), g.to = Math.max(g.to, l.to), g.people.some((p) => p.id === person.id) || g.people.push(person));
      else groups.push({ from: l.from, to: l.to, people: [person] });
    }
    return groups.reverse().map((g) => ({ ...g, day }));
  });
  const coming = [0, 1, 2, 3].flatMap((n) => week.day(n)?.coming.filter((e) => e.places.includes(place.id)).map((e) => ({ e, n })) ?? []);
  return (
    <>
      <Head mark={<PlaceMark place={place} />} title={place.name} line={placeKind(place)} />
      <p className="hereline">
        <Avatars people={here} />
        <span className={here.length ? undefined : "soft"}>{here.length ? t("place.here", { names: names(here, true) }) : t("place.nobody")}</span>
      </p>
      {coming.length > 0 && (
        <Block title={t("place.next")}>
          <ul className="list">{coming.map(({ e, n }) => <ComingRow key={e.thread} week={week} event={e} day={n} />)}</ul>
        </Block>
      )}
      <Block title={t("place.thisWeek")}>
        {visits.length === 0 && <p className="soft">{t("place.noVisits")}</p>}
        <ul className="list">
          {visits.map((v) => (
            <li key={v.from}>
              <button className="li" onClick={() => showAt((v.from + Math.min(v.to, nowMs())) / 2, [place.at])}>
                <div>
                  <b>{v.day ? weekdayOf(v.from, true) : t("circle.today")}</b>
                  <div className="small soft">{spanOf(v)}</div>
                </div>
                <Avatars people={v.people} />
              </button>
            </li>
          ))}
        </ul>
      </Block>
      <div className="acts">
        <button className="b" onClick={() => askAbout({ kind: "place", id: place.id, label: place.name })}>
          <MessageCircle className="i" aria-hidden="true" />
          {t("circle.askThis")}
        </button>
      </div>
    </>
  );
}

function DayAhead({ week, day }: { week: Week; day: number }) {
  const events = week.day(day)?.coming ?? [];
  return (
    <>
      <h2>{weekdayOf(startOf(day), true)}</h2>
      {events.length === 0 && <p className="soft" style={{ marginTop: 8 }}>{t("circle.nothingAhead")}</p>}
      {events.map((e) => (
        <div key={e.thread} className="aheadc">
          <span className="will-t">{e.when ? hourMinute(Date.parse(e.when)) : t("circle.morning")}</span>
          <h3>{e.title}</h3>
          <p className="soft">{where(week, e)}</p>
          <Link className="b" to="/threads/$id" params={{ id: e.thread }} viewTransition>{t("circle.openThread")}</Link>
        </div>
      ))}
    </>
  );
}
