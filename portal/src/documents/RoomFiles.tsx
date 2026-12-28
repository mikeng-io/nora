import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useRef, type ReactNode } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNames } from "../shell/people";
import { Nothing, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { dotted, KIND, kindOf, NOBODY, size } from "./files";

/** A file in a list. `by` is who sent it, and is not there for one that Nora made. */
export type FileRowData = { id: string; name: string | null; type: string; size: number; when: string; by?: { id: string; name: string | null } };
type Row = FileRowData;
export const madeRow = (f: Schemas["ExportItem"]): Row => ({ id: f.id, name: f.title, type: f.media_type, size: f.size, when: f.created_at });
const sentRow = (f: Schemas["AttachmentItem"]): Row => ({ id: f.id, name: f.name, type: f.blob.media_type, size: f.blob.size, when: f.sent_at, by: f.sent_by ?? NOBODY });

/** `room` where files of several rooms stand together; `whose` where Nora's stand among those of others. */
export function FileRow({ row, room, whose = false }: { row: Row; room?: string | null; whose?: boolean }) {
  const { icon: Icon, name } = KIND[kindOf(row.type)], names = useNames();
  return (
    <li>
      <Link className="li" to="/files/$id" params={{ id: row.id }} viewTransition>
        <span className="tile"><Icon className="i" aria-hidden="true" /></span>
        <div>
          <b className="filename" dir="auto">{row.name ?? t("file.unnamed")}</b>
          <div className="small soft">{dotted([t(name), size(row.size), room, whose && (row.by ? t("files.sentBy", { name: names([row.by], true) }) : t("files.madeByNora")), clock(row.when)])}</div>
        </div>
      </Link>
    </li>
  );
}

const later = (a: Row, b: Row) => Date.parse(b.when) - Date.parse(a.when);

/** The files of one room, newest first: what people sent there and what Nora made for it. With `few` only the newest, and a way to all of them. */
export function RoomFiles({ unit, room, few, render }: { unit: string; room: string; few?: number; /** Draws the rows in place of the short list, such as as a table on the Files tab. */ render?: (rows: FileRowData[]) => ReactNode }) {
  const sent = useInfiniteQuery(q.attachments(unit, room)), made = useQuery(q.filesOf(room));
  const pages = sent.data?.pages.map((p) => p.payload) ?? [], more = sent.hasNextPage;
  // One page that is not theirs to see any more says the same of those before it.
  const hidden = pages.some((p) => !p), theirs = hidden ? [] : pages.flatMap((p) => p!.items).map(sentRow), oldest = theirs.at(-1);
  // Where the first look found none, it is not known how far it went, so what Nora made stands there and others may come between.
  const between = more && !pages[0]?.items.length;
  // While older ones are still to come, one that Nora made earlier than those here would stand where they belong.
  const hers = (made.data?.payload?.items ?? []).map(madeRow).filter((f) => !more || between || !oldest || later(oldest, f) >= 0);
  const all = [...theirs, ...hers].sort(later), rows = all.slice(0, few);
  const partly = made.data?.payload?.complete === false || pages.some((p) => p?.complete === false) || (!more && !!pages.at(-1)?.next_cursor);
  const both = sent.error && made.error && (sent.error instanceof Unserved) === (made.error instanceof Unserved);
  const list = useRef<HTMLDivElement>(null), had = useRef<Set<string> | null>(null);
  // The button may go with the last of them, so the keyboard is put on the first of those that came.
  useEffect(() => {
    const before = had.current;
    had.current = null;
    const first = before ? all.findIndex((f) => !before.has(f.id)) : -1;
    if (before && (first >= 0 || !more)) [...(list.current?.querySelectorAll("a") ?? [])].at(first)?.focus();
  }, [pages.length]);
  if (sent.isPending || made.isPending) return <Waiting what={t("read.files")} />;
  const answered = !sent.error && !made.error;
  return (
    <>
      <ReadNotice error={sent.error} what={t(both ? "read.files" : "read.sentFiles")} shownAt={sent.data ? sent.dataUpdatedAt : undefined} />
      {!both && <ReadNotice error={made.error} what={t("read.madeFiles")} shownAt={made.data ? made.dataUpdatedAt : undefined} />}
      {hidden && <p className="soft">{t("room.filesHidden")}</p>}
      {!rows.length && answered && !partly && !hidden && (more ? <p className="soft">{t("files.soFar")}</p> : few ? <p className="soft">{t("room.noFiles") + t("join.sentences") + t("files.noPictures")}</p> : <Nothing>{t("room.noFiles")}</Nothing>)}
      <div ref={list}>
        {render ? rows.length > 0 && render(rows)
          : <ul className="list">{rows.map((r) => <FileRow key={r.id} row={r} whose />)}</ul>}
      </div>
      {between && rows.length > 0 && <p className="small soft">{t("files.between")}</p>}
      {partly && <p className="small soft">{t("files.partly")}</p>}
      {few ? (all.length > few || more) && <Link className="b sm show-all" to="/documents" search={{ tab: "files", room }} viewTransition>{t("files.all")}</Link>
        : more && <button type="button" className="b further" aria-busy={sent.isFetchingNextPage} onClick={() => { if (sent.isFetching) return; had.current = new Set(all.map((f) => f.id)); void sent.fetchNextPage().then(({ isError }) => { if (isError) had.current = null; }); }}>{t("documents.further")}</button>}
    </>
  );
}
