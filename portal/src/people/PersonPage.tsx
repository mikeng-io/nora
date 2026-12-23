import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import type { CSSProperties } from "react";
import { Unserved } from "../api/client";
import { refers } from "../api/messages";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { known, useWeek, type Week } from "../circle/data";
import { EventRow } from "../circle/Events";
import { legAt, type Track } from "../circle/movement";
import { PlaceRow, Unread } from "../circle/Panel";
import { knownUntil, signal, usePeople, whereNow } from "../circle/signal";
import { legName, spanOf, told, useWhereNow, whereabouts } from "../circle/words";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { useNow } from "../now";
import { Avatar, hue, nameOf, platformName } from "../shell/people";
import { useMe } from "../shell/session";
import { Strip } from "../pictures/Strip";
import { useThreads } from "../threads/data";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { ThreadLinks } from "../threads/ThreadLinks";
import { failing, noMap, NotYet } from "./parts";

/** One person as the viewer may know them: where they are, their day, and what the two share. */
export function PersonPage({ id }: { id: string }) {
  const read = useQuery(q.person(id));
  const rooms = useQuery(q.rooms);
  const me = useMe()?.person;
  const mine = id === me?.id;
  const coming = useQuery(q.mapEvents), kept = useQuery(q.mapPlaces);
  const week = useWeek([0]);
  const track = week.tracks(0).find((tr) => tr.person.id === id);
  const threads = useThreads();
  // Where no route gives a person, their name may still be known: one's own, or as "Go to" finds them, from a thread they are in or from the map.
  const unserved = read.error instanceof Unserved;
  const { people, error: unseen } = usePeople(), listed = people?.find((p) => p.person.id === id)?.person;
  const met = threads.items.flatMap((th) => th.people).filter((p) => p.id === id);
  const person = read.data?.payload ?? (unserved ? (mine ? me : met.find((p) => p.name) ?? listed ?? met[0]) : undefined);
  const settled = (threads.all || !!threads.error) && (!!people || !!unseen);
  const theirs = threads.items.filter((th) => th.people.some((p) => p.id === id));
  // On another's page a row says what they answered, so it asks the viewer nothing.
  const events = week.events.filter((c) => c.event.people.some((p) => p.person.id === id && (mine || p.answer !== "no")));
  const places = week.read.places.filter((p) => p.by.some((b) => b.id === id));
  const allRooms = rooms.data?.payload?.items ?? [];
  const members = useQueries({ queries: allRooms.map((r) => q.roomPeople(r.id)) });
  const shared = allRooms.filter((_, i) => members[i]?.data?.payload?.some((p) => p.id === id));
  const membersError = members.find((m) => m.error)?.error;
  const about = (
    <section className="blk">
      <h2>{t("nav.threads")}</h2>
      <ReadNotice error={threads.error} what={t("read.threads")} />
      {!threads.all && !threads.error && theirs.length === 0 && <Waiting what={t("read.threads")} many={2} />}
      {threads.all && !threads.partly && theirs.length === 0 && <p className="soft">{t(mine ? "person.noThreadsYou" : "person.noThreads")}</p>}
      <ThreadLinks threads={theirs} />
      {threads.partly && <p className="small soft">{t("read.partly")}</p>}
    </section>
  );
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      <ReadNotice error={failing(read.error)} what={t("read.people")} />
      {read.isPending && <Waiting what={t("read.people")} like="page" many={4} />}
      {read.data?.outcome === "nothing_found" && <NotThere>{t("person.notThere")}</NotThere>}
      {unserved && !person && (!settled ? <Waiting what={t("read.people")} like="page" many={4} /> : <>
        <ReadNotice error={threads.error} what={t("read.threads")} />
        <p className="soft">{t("person.unserved")}</p>
      </>)}
      {person && (
        <>
          <div className="top of-person">
            <Avatar person={person} large />
            <div>
              <h1>{nameOf(person)}</h1>
              {/* Of somebody Circle does not list, nothing is said here either: not even that they do not share. */}
              {track ? <Whereabouts week={week} track={track} /> : (!unserved || listed) && <NotOnMap id={id} />}
            </div>
            {refers("person") && !mine && <button className="b" onClick={() => askAbout({ kind: "person", id, label: nameOf(person) })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("person.ask")}
            </button>}
          </div>
          <div className={unserved && !track ? "cols one" : "cols of-person"}>
            <div>
              <Unread week={week} days={[0]} />
              {events.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} of={mine ? undefined : id} linked />)}</ul>
                </section>
              )}
              {about}
              <Strip person={id} />
            </div>
            {!(unserved && !track) && <div className="side">
              {track && <Today week={week} track={track} />}
              {places.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.places")}</h2>
                  <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={[]} linked />)}</ul>
                </section>
              )}
              {!(membersError instanceof Unserved) && <section className="blk">
                <h2>{t(mine ? "circle.rooms" : "person.rooms")}</h2>
                <ReadNotice error={rooms.error ?? membersError} what={t("read.rooms")} />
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
              </section>}
            </div>}
          </div>
          {unserved ? settled && !listed && <p className="small soft not-yet">{t("person.unserved")}</p>
            : <NotYet parts={[[coming.error, "circle.coming"], [kept.error, "circle.places"], [membersError, mine ? "circle.rooms" : "person.rooms"]]} />}
        </>
      )}
    </div>
  );
}

function Whereabouts({ week, track }: { week: Week; track: Track }) {
  const now = useNow();
  signal.use();
  const w = whereabouts(week, track, now, true);
  return <p className="soft swap" key={w.line}>{told(w)}</p>;
}

function NotOnMap({ id }: { id: string }) {
  return <p className="soft">{useWhereNow()(id, useNow())}</p>;
}

/** Where they are, and today so far; each part opens the map at that moment. */
function Today({ week, track }: { week: Week; track: Track }) {
  const now = useNow();
  signal.use();
  const id = track.person.id;
  const until = knownUntil(id);
  const here = whereNow(track, now);
  const legs = known(track).reverse().slice(0, 5), on = legAt(track, until);
  return (
    <>
      {here && (
        <Link className="scene" to="/circle" search={{ who: id }} viewTransition>
          <CityPicture points={[here.at]} marks={[{ key: id, at: here.at, person: track.person }]} closest={14.8} still none={noMap} />
          <span><MapPin className="i" aria-hidden="true" />{t("person.follow")}</span>
        </Link>
      )}
      {/* A day that is no more than where they are now was told under their name. */}
      {(legs.length > 1 || (legs[0] && !(here && legs[0].on))) && <section className="blk">
        <h2>{t("circle.today")}</h2>
        <ol className="line dayl" style={{ "--h": hue(id), "--k": "18px" } as CSSProperties}>
          {legs.map((l) => (
            <li key={l.from} className={l.kind === "trip" ? "tr" : undefined} aria-current={l === on || undefined}>
              <Link className="go" to="/circle" search={{ who: id, at: new Date(l.to > until ? until : (l.from + l.to) / 2).toISOString() }} viewTransition>
                <div className={l.kind === "trip" ? "soft" : undefined}>{legName(week, l, until)}</div>
                <div className="small soft">{spanOf(l, until, [id])}</div>
              </Link>
            </li>
          ))}
        </ol>
      </section>}
    </>
  );
}
