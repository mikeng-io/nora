import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, FileText, MapPin, Paperclip } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";
import { Unserved } from "../api/client";
import type { Person, Read } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { EventRow } from "../circle/Events";
import { useInstant } from "../circle/moment";
import { Unread } from "../circle/Panel";
import { signal, whereNow } from "../circle/signal";
import { useWhereNow } from "../circle/words";
import { t } from "../i18n";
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
  const rooms = useQuery(q.rooms);
  const people = useQuery(q.roomPeople(id));
  const inRoom = useQuery(q.roomThreads(id));
  const threadIds = inRoom.data?.payload ?? [];
  const threads = useThreads();
  const coming = useQuery(q.mapEvents);
  const week = useWeek();
  const events = week?.events.filter((c) => threadIds.includes(c.event.thread)) ?? [];
  const documents = useQuery(q.documents);
  const files = useQuery(q.files);
  const names = useNames();
  const peopleHead = useRef<HTMLHeadingElement>(null);
  const r = room.data?.payload;
  const members = people.data?.payload ?? [];
  // A document and a file say their room by name only, which tells one room from another only where no other bears it.
  const told = !!r?.name && rooms.data?.payload?.items.every((o) => o.id === r.id || o.name !== r.name);
  const docs = told ? documents.data?.payload?.items.filter((d) => d.room === r!.name) ?? [] : [];
  const roomFiles = told ? files.data?.payload?.filter((f) => f.room === r!.name) ?? [] : [];
  const noPeople = people.error instanceof Unserved;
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
              {members.length > 0 && (
                <button type="button" className="who-here" aria-label={t("room.who", { names: names(members) })} onClick={() => peopleHead.current?.focus()}>
                  <Avatars people={members} />
                </button>
              )}
            </div>
          </div>
          <NotYet parts={[[people.error, "room.people"], [inRoom.error, "nav.threads"], [coming.error, "circle.coming"], [files.error, "read.files"]]} />
          <div className={noPeople ? "cols one" : "cols of-room"}>
            <div>
              {!(inRoom.error instanceof Unserved) && <section className="blk">
                <h2>{t("nav.threads")}</h2>
                <ReadNotice error={inRoom.error ?? threads.error} what={t("read.threads")} />
                {(inRoom.isPending || (threadIds.length > 0 && !threads.all && !threads.error)) && <Waiting what={t("read.threads")} />}
                {inRoom.data && threadIds.length === 0 && <p className="soft">{t("room.noThreads")}</p>}
                <ThreadLinks threads={threads.items.filter((th) => threadIds.includes(th.id))} />
              </section>}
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
                <ReadNotice error={rooms.error} what={t("read.rooms")} />
                {(documents.isPending || files.isPending || (rooms.isPending && !!r.name)) && <Waiting what={t("read.documents")} many={2} />}
                {documents.data && (files.data || files.error instanceof Unserved) && rooms.data && (
                  !told ? <p className="soft">{t("room.documentsUntold")}</p> : docs.length + roomFiles.length === 0 && <p className="soft">{t("room.noDocuments")}</p>
                )}
                <ul className="list">
                  {docs.map((d) => (
                    <li key={d.id}>
                      <Link className="li" to="/documents/$id" params={{ id: d.id }} viewTransition>
                        <FileText className="i" aria-hidden="true" />
                        <div>
                          <b>{d.title}</b>
                          <div className="small soft">{t("documents.updated", { time: clock(d.updated_at) })}</div>
                        </div>
                      </Link>
                    </li>
                  ))}
                  {roomFiles.map((f) => {
                    const row = (
                      <>
                        <Paperclip className="i" aria-hidden="true" />
                        <div>
                          <b>{f.name}</b>
                          <div className="small soft">{clock(f.at)}</div>
                        </div>
                      </>
                    );
                    // No route gives the file itself yet, so a row leads only to the document it came from.
                    return (
                      <li key={f.id}>
                        {f.document ? <Link className="li" to="/documents/$id" params={{ id: f.document }} viewTransition>{row}</Link> : <div className="li">{row}</div>}
                      </li>
                    );
                  })}
                </ul>
              </section>
            </div>
            {!noPeople && <div className="side"><Where key={id} people={people} head={peopleHead} /></div>}
          </div>
        </>
      )}
    </div>
  );
}

/** How many of a room's people stand in the list before the rest is asked for. */
const FIRST = 8;

/** The room's people, and the map of those who share where they are. */
function Where({ people, head }: { people: UseQueryResult<Read<Person[]>>; head: RefObject<HTMLHeadingElement | null> }) {
  const week = useWeek();
  const now = useInstant();
  const names = useNames();
  const where = useWhereNow();
  const [whole, setWhole] = useState(false);
  const rows = useRef<HTMLUListElement>(null);
  // The button goes with its press, so the keyboard is put on the first of those it opened.
  useEffect(() => { if (whole) rows.current?.querySelectorAll("a")[FIRST]?.focus(); }, [whole]);
  signal.use();
  const tracks = week?.tracks(0).filter((tr) => people.data?.payload?.some((p) => p.id === tr.person.id)) ?? [];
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
        <Held read={people} what={t("read.people")}>
          {(all) => (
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
