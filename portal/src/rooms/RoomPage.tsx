import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, FileText, MessageCircle } from "lucide-react";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { Avatar, Avatars, platformName, useNames } from "../shell/people";
import { threadQuery } from "../threads/data";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";

export function RoomPage({ id }: { id: string }) {
  const room = useQuery(q.room(id));
  const people = useQuery(q.roomPeople(id));
  const threadIds = useQuery(q.roomThreads(id)).data?.payload ?? [];
  const threads = useQueries({ queries: threadIds.map((tid) => threadQuery(tid)) });
  const documents = useQuery(q.documents);
  const files = useQuery(q.files);
  const names = useNames();
  const r = room.data?.payload;
  const docs = documents.data?.payload?.items.filter((d) => d.room === r?.name) ?? [];
  const roomFiles = files.data?.payload?.filter((f) => f.room === r?.name) ?? [];
  return (
    <div className="in">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      <ReadNotice error={room.error} what={t("read.room")} />
      {room.data?.outcome === "nothing_found" && <p className="soft">{t("room.notThere")}</p>}
      {r && (
        <>
          <div className="top">
            <div>
              <h1>{r.name ?? t("room.unnamed")}</h1>
              <p className="soft">{t("room.on", { platform: platformName(r.platform) })}</p>
            </div>
            <button className="b" onClick={() => askAbout({ kind: "place", id, label: r.name ?? id })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("room.ask")}
            </button>
          </div>
          <div className="blk" style={{ marginTop: 0 }}>
            <h2>{t("room.people")}</h2>
            <ul className="list">
              {people.data?.payload?.map((p) => (
                <li key={p.id}>
                  <Link className="li" to="/people/$id" params={{ id: p.id }}>
                    <Avatar person={p} />
                    <div><b>{names([p])}</b></div>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
          <div className="blk">
            <h2>{t("nav.threads")}</h2>
            {threadIds.length === 0 && <p className="soft">{t("room.noThreads")}</p>}
            <ul className="list">
              {threads.map((th, i) => {
                const d = th.data?.payload;
                return d ? (
                  <li key={threadIds[i]}>
                    <Link className="li" to="/threads/$id" params={{ id: d.id }} viewTransition>
                      <div>
                        <b>{d.text}</b>
                        <div className="small soft">
                          {d.next_delivery_at ? t("room.nextAt", { time: clock(d.next_delivery_at) }) : t("threads.keptInMind")}
                        </div>
                      </div>
                      <Avatars people={d.people} />
                    </Link>
                  </li>
                ) : null;
              })}
            </ul>
          </div>
          <div className="blk">
            <h2>{t("nav.documents")}</h2>
            {documents.data && docs.length === 0 && <p className="soft">{t("room.noDocuments")}</p>}
            <ul className="list">
              {docs.map((d) => (
                <li key={d.id}>
                  <Link className="li" to="/documents/$id" params={{ id: d.id }}>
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
                  <Link className="li" to="/documents" search={{ tab: "files" }}>
                    <FileText className="i" aria-hidden="true" />
                    <div>
                      <b>{f.name}</b>
                      <div className="small soft">{clock(f.at)}</div>
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </>
      )}
    </div>
  );
}
