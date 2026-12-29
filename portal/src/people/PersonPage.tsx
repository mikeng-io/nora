import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import { lazy, useEffect, useState, type CSSProperties } from "react";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { known, useWeek, type Week } from "../circle/data";
import { EventRow } from "../circle/Events";
import { legAt, type Track } from "../circle/movement";
import { PlaceRow, Unread } from "../circle/Panel";
import { knownUntil, signal, usePeople, whereNow } from "../circle/signal";
import { WhereToCome } from "../circle/parts";
import { legName, spanOf, told, useWhereNow, whereabouts } from "../circle/words";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { useNow } from "../now";
import { Late } from "../shell/Late";
import { Avatar, hue, nameOf } from "../shell/people";
import { RoomLine } from "../shell/rooms";
import { useMe } from "../shell/session";
import { useGallery } from "../pictures/data";
import { Strip } from "../pictures/Strip";
import { useThreads } from "../threads/data";
import { first, NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { Arches } from "../shell/icons";
import { ThreadLinks } from "../threads/ThreadLinks";
import { noMap, UnservedParts } from "./parts";
import { StatisticsComing } from "./StatisticsComing";

/** The last days come after the rest of the page, and so does what draws them. */
const Statistics = lazy(() => import("./Statistics").then((m) => ({ default: m.Statistics })));

/** How long the page waits to know whether there is a map, in ms. After that it may come late and move the page once. */
const MAP_WAIT = 1_500;

/** One person as the viewer may know them: where they are, their day, and what the two share. */
export function PersonPage({ id }: { id: string }) {
  const read = useQuery(q.person(id));
  const me = useMe()?.person;
  const mine = id === me?.id, gallery = useGallery();
  const rooms = useQuery(mine ? q.rooms : q.roomsWith(id));
  const coming = useQuery(q.mapEvents);
  const week = useWeek([0]);
  const track = week.tracks(0).find((tr) => tr.person.id === id);
  const threads = useThreads();
  // Everybody was read with how they are drawn, which is as much as their own read says.
  const listed = useQuery(q.people).data?.payload?.items.find((p) => p.id === id), person = read.isPending ? listed : read.data?.payload;
  const theirs = threads.items.filter((th) => th.people.some((p) => p.id === id));
  // On another's page a row says what they answered, so it asks the viewer nothing.
  const events = week.events.filter((c) => (c.event.by?.id === id || c.event.people.some((p) => p.person.id === id)) && (mine || !c.event.people.some((p) => p.person.id === id && p.answer === "no")));
  const places = week.read.places.filter((p) => [...p.people, p.saved_by].some((b) => b?.id === id));
  const shared = rooms.data?.payload?.items ?? [];
  // Nora can be asked about somebody of the primary unit's rooms, and nothing is said against it before the rooms tell.
  const reached = !rooms.data?.payload || shared.some((r) => r.unit_primary);
  /** On a phone their map stands above all the rest, so until it is known whether there is one only shapes stand under their name. */
  const asked = usePeople().isPending, [enough, setEnough] = useState(false), placing = asked && !enough;
  useEffect(() => { const timer = setTimeout(() => setEnough(true), MAP_WAIT); return () => clearTimeout(timer); }, []);
  /** What is coming stands above the threads, so both come at once and neither moves the other. */
  const waits = placing || first(coming) || (!threads.all && !threads.error && theirs.length === 0);
  const about = (
    <section className="blk">
      <h2>{t("nav.threads")}</h2>
      <ReadNotice error={threads.error} what={t("read.threads")} />
      {threads.all && !threads.partly && theirs.length === 0 && <p className="soft">{t(mine ? "person.noThreadsYou" : "person.noThreads")}</p>}
      <ThreadLinks threads={theirs} />
      {threads.partly && <p className="small soft">{t("read.partly")}</p>}
      {theirs.length > 0 && <Link className="b sm show-all" to="/graph" search={{ who: id }} viewTransition><Arches />{t("graph.inGraph")}</Link>}
    </section>
  );
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      {!person && read.error && <h1>{t("read.people")}</h1>}
      <ReadNotice error={read.error} what={t("read.people")} />
      {read.isPending && !person && <Waiting what={t("read.people")} like="page" many={4} />}
      {read.data?.outcome === "nothing_found" && <NotThere title={t("person.notThere")} />}
      {person && (
        <>
          <div className="top of-person">
            <Avatar person={person} large />
            <div>
              <h1>{mine ? person.name ?? t("nav.you") : nameOf(person)}</h1>
              {track ? <Whereabouts week={week} track={track} /> : <NotOnMap id={id} />}
            </div>
            {!mine && reached && <button className="b" onClick={() => askAbout({ kind: "person", id, label: nameOf(person) })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("person.ask")}
            </button>}
          </div>
          <div className="cols of-person">
            <div>
              <Unread week={week} days={[0]} />
              {!waits && events.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} of={mine ? undefined : id} linked />)}</ul>
                </section>
              )}
              {waits ? <section className="blk" key="coming"><Waiting what={t(first(coming) ? "read.events" : "read.threads")} many={3} /></section> : about}
              {gallery && !placing && <Strip person={id} />}
            </div>
            <div className="side">
              {placing ? <div className="scene"><Waiting what={t("read.map")} like="map" /></div> : (
                <>
                  {track && <Today week={week} track={track} />}
                  {track && <Late meanwhile={<StatisticsComing person={id} />}><Statistics person={id} /></Late>}
                  {places.length > 0 && (
                    <section className="blk">
                      <h2>{t("circle.places")}</h2>
                      <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={[]} linked />)}</ul>
                    </section>
                  )}
                  <section className="blk">
                    <h2>{t(mine ? "circle.rooms" : "person.rooms")}</h2>
                    <ReadNotice error={rooms.error} what={t("read.rooms")} />
                    {rooms.isPending && <Waiting what={t("read.rooms")} many={1} />}
                    {!shared.length && rooms.data && <p className="soft">{t("read.nothing")}</p>}
                    <ul className="list">
                      {shared.map((r) => (
                        <li key={r.id}>
                          <Link className="li" to="/rooms/$id" params={{ id: r.id }} viewTransition>
                            <RoomLine room={r} />
                          </Link>
                        </li>
                      ))}
                    </ul>
                  </section>
                </>
              )}
            </div>
          </div>
          <UnservedParts parts={[[coming.error, "circle.coming"]]} />
        </>
      )}
    </div>
  );
}

function Whereabouts({ week, track }: { week: Week; track: Track }) {
  const now = useNow();
  signal.use();
  const w = whereabouts(week, track, now, true);
  return w.line ? <p className="soft swap" key={w.line}>{told(w)}</p> : <div className="soft"><WhereToCome /></div>;
}

function NotOnMap({ id }: { id: string }) {
  const where = useWhereNow()(id, useNow());
  return where ? <p className="soft">{where}</p> : <div className="soft"><WhereToCome /></div>;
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
