import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import type { CSSProperties } from "react";
import { refers } from "../api/messages";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { known, useWeek, type Week } from "../circle/data";
import { EventRow } from "../circle/Events";
import { useInstant } from "../circle/moment";
import type { Track } from "../circle/movement";
import { PlaceRow } from "../circle/Panel";
import { knownUntil, placed, signal, whereNow } from "../circle/signal";
import { legHow, legName, spanOf, useWhereNow, whereabouts } from "../circle/words";
import { askAbout } from "../conversation/state";
import { parts, t } from "../i18n";
import { Avatar, hue, platformName } from "../shell/people";
import { useMe } from "../shell/session";
import { Strip } from "../pictures/Strip";
import { useThreads } from "../threads/data";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { ThreadLinks } from "../threads/ThreadLinks";

/** One person as the viewer may know them: where they are, their day, and what the two share. */
export function PersonPage({ id }: { id: string }) {
  const people = useQuery(q.people);
  const rooms = useQuery(q.rooms);
  const me = useMe()?.person.id;
  const person = people.data?.payload?.find((p) => p.id === id);
  const name = id === me ? t("people.you") : person?.name;
  const week = useWeek();
  const track = week?.tracks(0).find((tr) => tr.person.id === id);
  const threads = useThreads();
  const theirs = threads.items.filter((th) => th.people.some((p) => p.id === id));
  const events = week?.events.filter((c) => c.event.people.some((p) => p.person.id === id)) ?? [];
  const places = week?.read.places.filter((p) => p.by.some((b) => b.id === id)) ?? [];
  const allRooms = rooms.data?.payload?.items ?? [];
  const members = useQueries({ queries: allRooms.map((r) => q.roomPeople(r.id)) });
  const shared = allRooms.filter((_, i) => members[i]?.data?.payload?.some((p) => p.id === id));
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      <ReadNotice error={people.error} what={t("read.people")} />
      {people.isPending && <Waiting what={t("read.people")} like="page" many={4} />}
      {people.data && !person && <NotThere>{t("person.notThere")}</NotThere>}
      {person && name && (
        <>
          <div className="top" style={{ alignItems: "center" }}>
            <Avatar person={{ id, name: person.name }} large />
            <div>
              <h1>{name}</h1>
              {week && track ? <Whereabouts week={week} track={track} /> : <NotOnMap id={id} />}
            </div>
            {refers && <button className="b" onClick={() => askAbout({ kind: "person", id, label: person.name })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("person.ask")}
            </button>}
          </div>
          <div className="cols first">
            <div>
              {events.length > 0 && week && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} linked />)}</ul>
                </section>
              )}
              <section className="blk">
                <h2>{t("nav.threads")}</h2>
                <ReadNotice error={threads.error} what={t("read.threads")} />
                {!threads.all && !threads.error && theirs.length === 0 && <Waiting what={t("read.threads")} many={2} />}
                {threads.all && theirs.length === 0 && <p className="soft">{t("person.noThreads")}</p>}
                <ThreadLinks threads={theirs} />
              </section>
              <Strip person={id} />
            </div>
            <div className="side">
              {week && track && <Today week={week} track={track} />}
              {places.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.places")}</h2>
                  <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={[]} linked />)}</ul>
                </section>
              )}
              <section className="blk">
                <h2>{t(id === me ? "circle.rooms" : "person.rooms")}</h2>
                <ReadNotice error={rooms.error ?? members.find((m) => m.error)?.error} what={t("read.rooms")} />
                {!shared.length && !rooms.error && (rooms.isPending || members.some((m) => m.isPending)) && <Waiting what={t("read.rooms")} many={1} />}
                {!shared.length && rooms.data && members.every((m) => m.data) && <p className="soft">{t("read.nothing")}</p>}
                <ul className="list">
                  {shared.map((r) => (
                    <li key={r.id}>
                      <Link className="li" to="/rooms/$id" params={{ id: r.id }} viewTransition>
                        <div>
                          <b>{r.name ?? t("room.unnamed")}</b>
                          <div className="small soft">{platformName(r.platform)}</div>
                        </div>
                      </Link>
                    </li>
                  ))}
                </ul>
              </section>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function Whereabouts({ week, track }: { week: Week; track: Track }) {
  const now = useInstant();
  signal.use();
  const w = whereabouts(week, track, now, true);
  return <p className="soft swap" key={w.line}>{[w.line, w.age].filter(Boolean).join(" · ")}</p>;
}

function NotOnMap({ id }: { id: string }) {
  return <p className="soft">{useWhereNow()(id, useInstant())}</p>;
}

/** Where they are, and today so far; each part opens the map at that moment. */
function Today({ week, track }: { week: Week; track: Track }) {
  const now = useInstant();
  signal.use();
  const id = track.person.id;
  const until = knownUntil(id);
  const here = whereNow(track, now);
  const legs = known(track).reverse().slice(0, 5);
  return (
    <>
      {here && (
        <Link className="scene" to="/circle" search={{ who: id }} viewTransition>
          <CityPicture points={[here.at]} marks={[{ key: id, at: here.at, person: track.person }]} closest={14.8} still />
          <span><MapPin className="i" aria-hidden="true" />{t("person.follow")}</span>
        </Link>
      )}
      {legs.length > 0 && <section className="blk">
        <h2>{t("circle.today")}</h2>
        <ol className="line dayl" style={{ "--h": hue(id), "--k": "18px" } as CSSProperties}>
          {legs.map((l) => (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={(l.from <= until && until < l.to) || undefined}>
              <Link className="go" to="/circle" search={{ who: id, at: new Date(l.to > until ? until : (l.from + l.to) / 2).toISOString() }} viewTransition>
                <div className={l.kind === "trip" ? "soft" : undefined}>{legName(week, l, until)}</div>
                <div className="small soft">{parts([spanOf(l, until, placed(id)), legHow(l)])}</div>
              </Link>
            </li>
          ))}
        </ol>
      </section>}
    </>
  );
}
