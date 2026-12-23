import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, FileText, MapPin, Paperclip } from "lucide-react";
import type { Person } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { EventRow } from "../circle/Events";
import { useInstant } from "../circle/moment";
import { signal, whereNow } from "../circle/signal";
import { useWhereNow } from "../circle/words";
import { t } from "../i18n";
import { Avatar, platformName, useNames } from "../shell/people";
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
  const threadIds = inRoom.data?.payload ?? [];
  const threads = useThreads();
  const week = useWeek();
  const events = week?.events.filter((c) => threadIds.includes(c.event.thread)) ?? [];
  const documents = useQuery(q.documents);
  const files = useQuery(q.files);
  const r = room.data?.payload;
  const docs = documents.data?.payload?.items.filter((d) => d.room === r?.name) ?? [];
  const roomFiles = files.data?.payload?.items.filter((f) => f.room && f.room === r?.name) ?? [];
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
            </div>
          </div>
          <div className="cols">
            <div>
              <section className="blk">
                <h2>{t("nav.threads")}</h2>
                <ReadNotice error={inRoom.error ?? threads.error} what={t("read.threads")} />
                {(inRoom.isPending || (threadIds.length > 0 && !threads.all && !threads.error)) && <Waiting what={t("read.threads")} />}
                {inRoom.data && threadIds.length === 0 && <p className="soft">{t("room.noThreads")}</p>}
                <ThreadLinks threads={threads.items.filter((th) => threadIds.includes(th.id))} />
              </section>
              {week && events.length > 0 && (
                <section className="blk">
                  <h2>{t("circle.coming")}</h2>
                  <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} linked />)}</ul>
                </section>
              )}
              <section className="blk">
                <h2>{t("nav.documents")}</h2>
                <ReadNotice error={documents.error} what={t("read.documents")} />
                <ReadNotice error={files.error} what={t("read.files")} />
                {(documents.isPending || files.isPending) && <Waiting what={t("read.documents")} many={2} />}
                {documents.data && files.data && docs.length + roomFiles.length === 0 && <p className="soft">{t("room.noDocuments")}</p>}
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
            <div className="side">
              <Held read={people} what={t("read.people")}>{(all) => <Where people={all} />}</Held>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

/** The room's people, and the map of those who share where they are. */
function Where({ people }: { people: Person[] }) {
  const week = useWeek();
  const now = useInstant();
  const names = useNames();
  const where = useWhereNow();
  signal.use();
  const tracks = week?.tracks(0).filter((tr) => people.some((p) => p.id === tr.person.id)) ?? [];
  const marks = tracks.flatMap((tr) => {
    const l = whereNow(tr, now);
    return l ? [{ key: tr.person.id, at: l.at, person: tr.person }] : [];
  });
  return (
    <>
      {marks.length > 0 && (
        <Link className="scene" to="/circle" viewTransition>
          <CityPicture points={marks.map((m) => m.at)} marks={marks} closest={14.8} margin={32} foot={56} still />
          <span><MapPin className="i" aria-hidden="true" />{t("frame.openMap")}</span>
        </Link>
      )}
      <section className="blk">
        <h2>{t("room.people")}</h2>
        <ul className="list">
          {people.map((p) => (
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
      </section>
    </>
  );
}
