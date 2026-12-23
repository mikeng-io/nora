import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { SegmentedControl } from "glisse";
import { Search } from "lucide-react";
import { useDeferredValue, useMemo } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { useNear } from "../blocks/shared";
import { t } from "../i18n";
import { First } from "../shell/First";
import { Cut, Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { dotted, KIND, kindOf, size } from "./files";
import { DocumentView, readDocument } from "./render";
import { sought } from "./search";
import { sheetName } from "./sheet";

export default function DocumentsPage({ tab }: { tab: "documents" | "archived" | "files" }) {
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("documents.title")}</h1>
          <p className="soft">{t(tab === "files" ? "files.lede" : "documents.lede")}</p>
        </div>
      </div>
      <nav className="tabs" aria-label={t("documents.title")}>
        <Link to="/documents" search={{}} activeOptions={{ exact: true }} aria-current={tab === "archived" ? "page" : undefined}>{t("documents.tab")}</Link>
        <Link to="/documents" search={{ tab: "files" }} activeOptions={{ exact: true }}>{t("files.tab")}</Link>
      </nav>
      {tab === "files" ? <Files /> : <Documents state={tab === "archived" ? "archived" : "active"} />}
    </div>
  );
}

function Documents({ state }: { state: "active" | "archived" }) {
  const text = sought.use();
  const query = useDeferredValue(text.trim());
  const navigate = useNavigate();
  const all = useQuery(state === "archived" ? q.archived : q.documents);
  // While somebody types, what was found stays until there is more to show. That nothing was found holds only for its own words.
  const found = useInfiniteQuery({ ...q.documentSearch(query, state), enabled: query.length > 0, placeholderData: (before, of) => (of?.queryKey[2] === state && before?.pages.some((p) => p.payload?.items.length) ? before : undefined) });
  const list = query ? found : all;
  const pages = (query ? found.data?.pages : all.data && [all.data])?.map((p) => p.payload);
  const items = pages?.flatMap((p) => (p?.items ?? []).filter((d) => "title" in d)) ?? [], partly = pages?.some((p) => p?.complete === false);
  return (
    <>
      <div className="finding">
        <div className="search">
          <Search className="i" aria-hidden="true" />
          <label className="sr" htmlFor="doc-search">{t("documents.search")}</label>
          <input id="doc-search" className="input" maxLength={200} placeholder={t("documents.search")} value={text} onChange={(e) => sought.set(e.target.value)} />
        </div>
        <SegmentedControl aria-label={t("documents.which")} value={state} onValueChange={(to) => void navigate({ to: "/documents", search: to === "archived" ? { tab: "archived" } : {}, replace: true })} items={(["active", "archived"] as const).map((value) => ({ value, label: t(`documents.${value}`) }))} />
      </div>
      <ReadNotice error={list.error} what={t("read.documents")} shownAt={list.data ? list.dataUpdatedAt : undefined} />
      {list.isPending && <Waiting what={t("read.documents")} like="leaves" />}
      {pages && items.length === 0 && !partly && (query || state === "archived" ? <Nothing>{t(query ? "documents.noneFound" : "documents.noneArchived")}</Nothing>
        : <First of="documents" title="documents.none"><p className="soft">{t("documents.noneBrings")}</p></First>)}
      <ul className="leaves">{items.map((d) => <Sheet key={d.id} item={d} />)}</ul>
      {partly && <p className="small soft">{t("read.partly")}</p>}
      {query && found.hasNextPage && <button type="button" className="b further" disabled={found.isFetchingNextPage} onClick={() => void found.fetchNextPage()}>{t("documents.further")}</button>}
    </>
  );
}

/** A document as the page it is, small, read once somebody comes near it. Reading it here also has it ready when it is opened. */
function Sheet({ item: d }: { item: Schemas["DocumentItem"] }) {
  const [box, near] = useNear();
  const read = useQuery({ ...q.document(d.id), enabled: near }), whole = read.data?.payload;
  const root = useMemo(() => (whole ? readDocument(whole.spec) : null), [whole]);
  return (
    <li className="leaf">
      <div ref={box} className="paper" style={{ viewTransitionName: sheetName(d.id) }} aria-hidden="true" inert>{near && read.isPending && <Waiting what={d.title} like="words" many={5} />}{!read.isPending && !whole && <div className="nocopy"><Cut /></div>}{whole && <div className="swap"><DocumentView id={d.id} root={root} blobs={whole.blobs} brief /></div>}</div>
      <Link to="/documents/$id" params={{ id: d.id }} viewTransition>{d.title}</Link>
      <span className="small soft">{dotted([d.room && (d.room.name ?? t("room.unnamed")), clock(d.changed_at), !read.isPending && !whole && t("documents.noPreview")])}</span>
    </li>
  );
}

function Files() {
  return (
    <Held read={useQuery(q.files)} what={t("read.files")} none={<First of="files" title="files.none"><p className="soft">{t("files.noneBrings")}</p></First>}>{({ items }) => (
      <ul className="list">
        {items.map((f) => {
          const { icon: Icon, name } = KIND[kindOf(f.media_type)];
          return (
            <li key={f.id}>
              <Link className="li" to="/artifacts/$id" params={{ id: f.id }} viewTransition>
                <span className="tile"><Icon className="i" aria-hidden="true" /></span>
                <div>
                  <b className="filename" dir="auto">{f.title}</b>
                  <div className="small soft">{dotted([t(name), size(f.size), f.room && (f.room.name ?? t("room.unnamed")), clock(f.created_at)])}</div>
                </div>
              </Link>
            </li>
          );
        })}
      </ul>
    )}</Held>
  );
}
