import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { CircleAlert, Search } from "lucide-react";
import { useDeferredValue, useMemo } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { useNear } from "../blocks/shared";
import { t } from "../i18n";
import { First } from "../shell/First";
import { Cut, Nothing, NotThere, Waiting } from "../shell/states";
import { OneOf } from "../shell/OneOf";
import { Select } from "../shell/Select";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { dotted } from "./files";
import { DocumentView, readDocument } from "./render";
import FilesTable from "./FilesTable";
import { madeRow, RoomFiles } from "./RoomFiles";
import { sought } from "./search";
import { sheetName } from "./sheet";
import { calledRoom, useRoomName } from "../shell/rooms";

type Tab = "documents" | "archived" | "files";
/** What an address of this page holds, without what goes without saying. */
const at = (tab: Tab, room: string | undefined) => ({ ...(tab !== "documents" && { tab }), ...(room && { room }) });

export default function DocumentsPage({ tab, room }: { tab: Tab; room?: string | undefined }) {
  const one = useQuery({ ...q.room(room ?? ""), enabled: !!room }), r = one.data?.payload, named = { room: calledRoom(r ?? {}, true) };
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("documents.title")}</h1>
          <p className="soft">{room ? r && t(tab === "files" ? "files.ledeOf" : "documents.ledeOf", named) : t(tab === "files" ? "files.lede" : "documents.lede")}</p>
        </div>
        <RoomChoice tab={tab} room={room} name={r?.name} />
      </div>
      <nav className="tabs" aria-label={t("documents.title")}>
        <Link to="/documents" search={at("documents", room)} activeOptions={{ exact: true }} aria-current={tab !== "files" ? "page" : undefined}>{t("documents.tab")}</Link>
        <Link to="/documents" search={at("files", room)} activeOptions={{ exact: true }} aria-current={tab === "files" ? "page" : undefined}>{t("files.tab")}</Link>
      </nav>
      {one.data?.outcome === "nothing_found" ? <NotThere>{t("room.notThere")}</NotThere>
        : tab !== "files" ? <Documents state={tab === "archived" ? "archived" : "active"} room={room} />
        : !room ? <Files />
        : r ? <RoomFiles key={r.id} unit={r.unit} room={r.id} render={(rows) => <FilesTable rows={rows} whose partial />} />
        : <><ReadNotice error={one.error} what={t("read.room")} />{one.isPending && <Waiting what={t("read.files")} />}</>}
    </div>
  );
}

/** Which room's papers stand here. One that the list of rooms does not hold is there while it is the one shown. */
function RoomChoice({ tab, room, name }: { tab: Tab; room: string | undefined; name: string | null | undefined }) {
  const rooms = useQuery(q.rooms).data?.payload?.items ?? [], navigate = useNavigate();
  if (!rooms.length && !room) return null;
  return (
    <Select aria-label={t("documents.whichRoom")} value={room ?? ""} onChange={(e) => void navigate({ to: "/documents", search: at(tab, e.target.value), replace: true, viewTransition: false })}>
      <option value="">{t("documents.everyRoom")}</option>
      {rooms.map((r) => <option key={r.id} value={r.id}>{calledRoom(r)}</option>)}
      {room && !rooms.some((r) => r.id === room) && <option value={room}>{name ?? t("read.room")}</option>}
    </Select>
  );
}

function Documents({ state, room }: { state: "active" | "archived"; room: string | undefined }) {
  const text = sought.use();
  const query = useDeferredValue(text.trim());
  const navigate = useNavigate();
  const all = useQuery(room ? q.documentsOf(room, state) : state === "archived" ? q.archived : q.documents);
  // While somebody types, what was found stays until there is more to show. That nothing was found holds only for its own words.
  const found = useInfiniteQuery({ ...q.documentSearch(query, state, room), enabled: query.length > 0, placeholderData: (before, of) => (of?.queryKey[2] === state && of.queryKey[3] === (room ?? null) && before?.pages.some((p) => p.payload?.items.length) ? before : undefined) });
  const list = query ? found : all;
  const pages = (query ? found.data?.pages : all.data && [all.data])?.map((p) => p.payload);
  const items = pages?.flatMap((p) => (p?.items ?? []).filter((d) => "title" in d)) ?? [], partly = pages?.some((p) => p?.complete === false);
  return (
    <>
      <div className="finding">
        <div className="search">
          <Search className="i" aria-hidden="true" />
          <label className="sr" htmlFor="doc-search">{t("documents.search")}</label>
          <Input id="doc-search" maxLength={200} placeholder={t("documents.search")} value={text} onChange={(e) => sought.set(e.target.value)} />
        </div>
        <OneOf label={t("documents.which")} value={state} onChoose={(to) => void navigate({ to: "/documents", search: at(to === "archived" ? to : "documents", room), replace: true })} items={(["active", "archived"] as const).map((value) => ({ value, label: t(`documents.${value}`) }))} />
      </div>
      <ReadNotice error={list.error} what={t("read.documents")} shownAt={list.data ? list.dataUpdatedAt : undefined} />
      {list.isPending && <Waiting what={t("read.documents")} like="leaves" />}
      {pages && items.length === 0 && !partly && (query || state === "archived" ? <Nothing>{t(query ? "documents.noneFound" : "documents.noneArchived")}</Nothing>
        : room ? <Nothing>{t("room.noDocuments")}</Nothing>
        : <First of="documents" title="documents.none"><p className="soft">{t("documents.noneBrings")}</p></First>)}
      <ul className="leaves">{items.map((d) => <Sheet key={d.id} item={d} />)}</ul>
      {partly && <p className="small soft">{t("read.partly")}</p>}
      {query && found.hasNextPage && <Button variant="outline" className="further" disabled={found.isFetchingNextPage} onClick={() => void found.fetchNextPage()}>{t("documents.further")}</Button>}
    </>
  );
}

/** A document as the page it is, small, read once somebody comes near it. Reading it here also has it ready when it is opened. */
function Sheet({ item: d }: { item: Schemas["DocumentItem"] }) {
  const roomName = useRoomName();
  const [box, near] = useNear();
  const read = useQuery({ ...q.document(d.id), enabled: near }), whole = read.data?.payload;
  const root = useMemo(() => (whole ? readDocument(whole.spec) : null), [whole]);
  const gone = !!read.data && !whole, unread = !!read.error && !whole;
  return (
    <li className="leaf">
      <div ref={box} className="paper" style={{ viewTransitionName: sheetName(d.id) }} aria-hidden="true" inert>{near && read.isPending && <Waiting what={d.title} like="words" many={5} />}{gone && <div className="nocopy"><Cut /></div>}{unread && <div className="nocopy"><CircleAlert strokeWidth={1} /></div>}{whole && <div className="swap"><DocumentView id={d.id} root={root} blobs={whole.blobs} brief /></div>}</div>
      <Link to="/documents/$id" params={{ id: d.id }} viewTransition>{d.title}</Link>
      <span className="small soft">{dotted([d.room && roomName(d.room), clock(d.changed_at), gone && t("documents.gone"), unread && t("documents.noPreview")])}</span>
    </li>
  );
}

function Files() {
  const roomName = useRoomName();
  return (
    <Held read={useQuery(q.files)} what={t("read.files")} none={<First of="files" title="files.none"><p className="soft">{t("files.noneBrings")}</p></First>}>{({ items }) => (
      <FilesTable rows={items.map((f) => ({ ...madeRow(f), room: f.room && roomName(f.room) }))} />
    )}</Held>
  );
}
