import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, FileText, MapPin, Paperclip } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { EventRow } from "../circle/Events";
import { Unread } from "../circle/Panel";
import { signal, whereNow } from "../circle/signal";
import { useWhereNow } from "../circle/words";
import { t } from "../i18n";
import { useNow } from "../now";
import { failing, noMap, NotYet } from "../people/parts";
import { Avatar, Avatars, platformName, useNames } from "../shell/people";
import { useThreads } from "../threads/data";
import { NotThere, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { ThreadLinks } from "../threads/ThreadLinks";
import { clock } from "../time";

/** A room as Nora works in it: what is going on, what is planned, what she wrote, and who is where. */
export function RoomPage({ id }: { id: string }) {
  const room = useQuery(q.room(id));
  const people = useQuery(q.roomPeople(id));
  const inRoom = useQuery(q.roomThreads(id));
  const threads = useThreads();
  // Until a route gives a room's threads, they are those that name it.
  const named = inRoom.error instanceof Unserved;
  const threadIds = inRoom.data?.payload ?? (named ? threads.items.filter((th) => th.room?.id === id).map((th) => th.id) : []);
  const coming = useQuery(q.mapEvents);
  const week = useWeek();
  const events = week?.events.filter((c) => threadIds.includes(c.event.thread)) ?? [];
  const documents = useQuery(q.documents);
  const files = useQuery(q.files);
  const names = useNames();
  const peopleHead = useRef<HTMLHeadingElement>(null);
  const r = room.data?.payload;
  const members = people.data?.payload?.items ?? [];
  const docs = (r && documents.data?.payload?.items.filter((d) => d.room?.id === r.id)) ?? [];
  const roomFiles = (r && files.data?.payload?.items.filter((f) => f.room?.id === r.id)) ?? [];
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      <ReadNotice error={room.error} what={t("read.room")} />
      {room.isPending && <Waiting what={t("read.room")} like="page" many={4} />}
      {room.data?.outcome === "nothing_found" && <NotThere>{t("room.notThere")}</NotThere>}
      {r && (
        <>
          <div className="top">
            <div>
              <h1>{r.name ?? t("room.unnamed")}</h1>
              <p className="soft">{t("room.on", { platform: platformName(r.platform) })}</p>
              {/* A list that is not whole is not read out as who is here. */}
              {members.length > 0 && people.data?.payload?.complete !== false && (
                <button type="button" className="who-here" aria-label={t("room.who", { names: names(members) })} onClick={() => peopleHead.current?.focus()}>
                  <Avatars people={members} />
                </button>
              )}
            </div>
          </div>
          <div className="cols of-room">
            <div>
              <section className="blk">
                <h2>{t("nav.threads")}</h2>
                <ReadNotice error={failing(inRoom.error) ?? threads.error} what={t("read.threads")} />
                {(inRoom.isPending || ((named ? !threadIds.length : threadIds.length > 0) && !threads.all && !threads.error)) && <Waiting what={t("read.threads")} />}
                {(named ? threads.all && !threads.partly : inRoom.data) && threadIds.length === 0 && <p className="soft">{t("room.noThreads")}</p>}
                <ThreadLinks threads={threads.items.filter((th) => threadIds.includes(th.id))} />
                {named && threads.partly && <p className="small soft">{t("read.partly")}</p>}
              </section>
              <Unread week={week} days={[]} />
              {week && events.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} linked />)}</ul>
                </section>
              )}
              <section className="blk papers">
                <h2>{t("nav.documents")}</h2>
                <ReadNotice error={documents.error} what={t("read.documents")} />
                <ReadNotice error={failing(files.error)} what={t("read.files")} />
                {(documents.isPending || files.isPending) && <Waiting what={t("read.documents")} many={2} />}
                {documents.data && (files.data || files.error instanceof Unserved) && docs.length + roomFiles.length === 0 && <p className="soft">{t("room.noDocuments")}</p>}
                <ul className="list">
                  {docs.map((d) => (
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
                  {roomFiles.map((f) => (
                    <li key={f.id}>
                      <Link className="li" to="/artifacts/$id" params={{ id: f.id }} viewTransition>
                        <Paperclip className="i" aria-hidden="true" />
                        <div>
                          <b>{f.title}</b>
                          <div className="small soft">{clock(f.created_at)}</div>
                        </div>
                      </Link>
                    </li>
                  ))}
                </ul>
              </section>
            </div>
            <div className="side"><Where key={id} people={people} head={peopleHead} /></div>
          </div>
          <NotYet parts={[[coming.error, "circle.coming"], [files.error, "read.files"]]} />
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
  const tracks = week?.tracks(0).filter((tr) => people.data?.payload?.items.some((p) => p.id === tr.person.id)) ?? [];
  const marks = tracks.flatMap((tr) => {
    const l = whereNow(tr, now);
    return l ? [{ key: tr.person.id, at: l.at, person: tr.person }] : [];
  });
  return (
    <>
      {marks.length > 0 && (
        <Link className="scene" to="/circle" viewTransition>
          <CityPicture points={marks.map((m) => m.at)} marks={marks} closest={14.8} margin={32} foot={56} still none={noMap} />
          <span><MapPin className="i" aria-hidden="true" />{t("frame.openMap")}</span>
        </Link>
      )}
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
                        <div className="small soft">{where(p.id, now)}</div>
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
