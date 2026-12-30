import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, FileText, MapPin } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { EventRow } from "../circle/Events";
import { Unread } from "../circle/Panel";
import { WhereToCome } from "../circle/parts";
import { signal, usePeople, whereNow } from "../circle/signal";
import { useWhereNow } from "../circle/words";
import { RoomFiles } from "../documents/RoomFiles";
import { t } from "../i18n";
import { useNow } from "../now";
import { noMap, UnservedParts } from "../people/parts";
import { Avatar, Avatars, platformName, useNames } from "../shell/people";
import { roomNote } from "../shell/rooms";
import { first, NotThere, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Arches } from "../shell/icons";
import { ThreadLinks } from "../threads/ThreadLinks";
import { clock } from "../time";

/** How many of a room's papers stand here, with a way to all of them. */
const FEW = 5;

/** A room as Nora works in it: what is going on, what is planned, what she wrote, what was sent there as a file, and who is where. */
export function RoomPage({ id }: { id: string }) {
  const room = useQuery(q.room(id));
  const people = useQuery(q.roomPeople(id));
  const coming = useQuery(q.mapEvents);
  const week = useWeek();
  const documents = useQuery(q.documentsOf(id));
  const names = useNames();
  const peopleHead = useRef<HTMLHeadingElement>(null);
  // The menu's rooms say it sooner than the room's own read.
  const listed = useQuery(q.rooms).data?.payload?.items.find((o) => o.id === id);
  const r = room.isPending ? listed : room.data?.payload, unit = listed?.unit ?? r?.unit;
  const inRoom = useQuery({ ...q.roomThreads(unit ?? "", id), enabled: !!unit }), threads = inRoom.data?.payload?.items ?? [];
  const events = week.events.filter((c) => threads.some((th) => th.id === c.event.thread));
  const members = people.data?.payload?.items ?? [];
  const docs = documents.data?.payload?.items ?? [], docsPartly = documents.data?.payload?.complete === false;
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      {!r && room.error && <h1>{t("read.room")}</h1>}
      <ReadNotice error={room.error} what={t("read.room")} />
      {room.isPending && !r && <Waiting what={t("read.room")} like="page" many={4} />}
      {room.data?.outcome === "nothing_found" && <NotThere title={t("room.notThere")} />}
      {r && (
        <>
          <div className="top">
            <div>
              <h1>{r.name ?? t("room.unnamed")}</h1>
              <p className="soft">{r.server ? roomNote(r) : t("room.on", { platform: platformName(r.platform) })}</p>
              {/* A list that is not whole is not read out as who is here. */}
              {/* Room for the faces, so that the page under them stays where it is when they come. */}
              {first(people) && <span className="who-here waits" aria-hidden="true"><span className="avs"><span className="av" /></span></span>}
              {members.length > 0 && people.data?.payload?.complete !== false && (
                <button type="button" className="who-here" aria-label={t("room.who", { names: names(members) })} onClick={() => peopleHead.current?.focus()}>
                  <Avatars people={members} />
                </button>
              )}
            </div>
          </div>
          {/* On a narrow page what is read late stands above the rest, which waits for it (styles.css). */}
          <div className="cols of-room" data-above={first(inRoom) || first(coming) || undefined} data-people={first(people) || undefined}>
            <div>
              <section className="blk">
                <h2>{t("nav.threads")}</h2>
                <ReadNotice error={inRoom.error} what={t("read.threads")} />
                {inRoom.isPending && <Waiting what={t("read.threads")} />}
                {inRoom.data && inRoom.data.payload?.complete !== false && threads.length === 0 && <p className="soft">{t("room.noThreads")}</p>}
                <ThreadLinks threads={threads} />
                {inRoom.data?.payload?.complete === false && <p className="small soft">{t("read.partly")}</p>}
                {threads.length > 0 && <Link className="b sm show-all" to="/graph" search={{ room: id }} viewTransition><Arches />{t("graph.inGraph")}</Link>}
              </section>
              <Unread week={week} days={[]} />
              {/* Under the threads once they are there: drawn before them it would be pushed down by them. */}
              {first(coming) && !first(inRoom) && <section className="blk"><Waiting what={t("read.events")} /></section>}
              {events.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} linked />)}</ul>
                </section>
              )}
              <section className="blk papers">
                <h2>{t("nav.documents")}</h2>
                <ReadNotice error={documents.error} what={t("read.documents")} />
                {documents.isPending && <Waiting what={t("read.documents")} />}
                {documents.data && !docsPartly && docs.length === 0 && <p className="soft">{t("room.noDocuments")}</p>}
                <ul className="list">
                  {docs.slice(0, FEW).map((d) => (
                    <li key={d.id}>
                      <Link className="li" to="/documents/$id" params={{ id: d.id }} viewTransition>
                        <FileText className="i" aria-hidden="true" />
                        <div>
                          <b>{d.title}</b>
                          <div className="small soft">{t("documents.updated", { time: clock(d.changed_at) })}</div>
                        </div>
                      </Link>
                    </li>
                  ))}
                </ul>
                {docsPartly && <p className="small soft">{t("read.partly")}</p>}
                {docs.length > FEW && <Link className="b sm show-all" to="/documents" search={{ room: id }} viewTransition>{t("documents.all")}</Link>}
              </section>
              <section className="blk papers">
                <h2>{t("files.tab")}</h2>
                <RoomFiles unit={r.unit} room={id} few={FEW} />
              </section>
            </div>
            <div className="side"><Where key={id} people={people} head={peopleHead} /></div>
          </div>
          <UnservedParts parts={[[coming.error, "circle.coming"]]} />
        </>
      )}
    </div>
  );
}

/** How many of a room's people stand in the list before the rest is asked for. */
const FIRST = 8;

/** The room's people, and the map of those who share where they are. */
function Where({ people, head }: { people: UseQueryResult<Schemas["room_members.list"]>; head: RefObject<HTMLHeadingElement | null> }) {
  const week = useWeek();
  const now = useNow();
  const names = useNames();
  const where = useWhereNow();
  const [whole, setWhole] = useState(false);
  const rows = useRef<HTMLUListElement>(null);
  // The button goes with its press, so the keyboard is put on the first of those it opened.
  useEffect(() => { if (whole) rows.current?.querySelectorAll("a")[FIRST]?.focus(); }, [whole]);
  signal.use();
  const toCome = usePeople().isPending || first(people);
  const tracks = week?.tracks(0).filter((tr) => people.data?.payload?.items.some((p) => p.id === tr.person.id)) ?? [];
  const marks = tracks.flatMap((tr) => {
    const l = whereNow(tr, now);
    return l ? [{ key: tr.person.id, at: l.at, person: tr.person }] : [];
  });
  return (
    <>
      {marks.length > 0 ? (
        <Link className="scene" to="/circle" viewTransition>
          <CityPicture points={marks.map((m) => m.at)} marks={marks} closest={14.8} margin={32} foot={56} still none={noMap} />
          <span><MapPin className="i" aria-hidden="true" />{t("frame.openMap")}</span>
        </Link>
      ) : toCome && <div className="scene"><Waiting what={t("read.map")} like="map" /></div>}
      <section className="blk">
        <h2 ref={head} tabIndex={-1}>{t("room.people")}</h2>
        <Held read={people} what={t("read.people")} short={t("read.notEverybody")} none={people.data?.outcome === "nothing_found" ? t("room.peopleHidden") : undefined}>
          {({ items: all }) => (
            <>
              <ul className="list" ref={rows}>
                {(whole ? all : all.slice(0, FIRST)).map((p) => (
                  <li key={p.id}>
                    <Link className="li" to="/people/$id" params={{ id: p.id }} viewTransition>
                      <Avatar person={p} />
                      <div>
                        <b>{names([p])}</b>
                        <div className="small soft">{where(p.id, now) || <WhereToCome />}</div>
                      </div>
                    </Link>
                  </li>
                ))}
              </ul>
              {!whole && all.length > FIRST && <button type="button" className="b sm show-all" onClick={() => setWhole(true)}>{t("room.showAll", { n: all.length })}</button>}
            </>
          )}
        </Held>
      </section>
    </>
  );
}
