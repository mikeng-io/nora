import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Paperclip, Search } from "lucide-react";
import { useDeferredValue, useMemo, useState } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { language, t } from "../i18n";
import { Cut, Nothing, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { DocumentView, readDocument } from "./render";
import { sheetName } from "./sheet";

export default function DocumentsPage({ tab }: { tab: "documents" | "files" }) {
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("documents.title")}</h1>
          <p className="soft">{t("documents.lede")}</p>
        </div>
      </div>
      <nav className="tabs" aria-label={t("documents.title")}>
        <Link to="/documents" search={{}} activeOptions={{ exact: true }}>{t("documents.tab")}</Link>
        <Link to="/documents" search={{ tab: "files" }} activeOptions={{ exact: true }}>{t("files.tab")}</Link>
      </nav>
      {tab === "files" ? <Files /> : <Documents />}
    </div>
  );
}

function Documents() {
  const [text, setText] = useState("");
  const query = useDeferredValue(text.trim());
  const all = useQuery(q.documents);
  // While somebody types, what was found stays until there is more to show. That nothing was found holds only for its own words.
  const found = useQuery({ ...q.documentSearch(query), enabled: query.length > 1, placeholderData: (before) => (before?.payload?.items.length ? before : undefined) });
  const list = query.length > 1 ? found : all;
  const items = (list.data?.payload?.items ?? []).filter((d) => "title" in d);
  return (
    <>
      <div className="search">
        <Search className="i" aria-hidden="true" />
        <label className="sr" htmlFor="doc-search">{t("documents.search")}</label>
        <input id="doc-search" className="input" placeholder={t("documents.search")} value={text} onChange={(e) => setText(e.target.value)} />
      </div>
      <ReadNotice error={list.error} what={t("read.documents")} shownAt={list.data ? list.dataUpdatedAt : undefined} />
      {list.isPending && <Waiting what={t("read.documents")} like="leaves" />}
      {list.data && items.length === 0 && <Nothing>{query ? t("documents.noneFound") : t("documents.none")}</Nothing>}
      <ul className="leaves">{items.map((d) => <Sheet key={d.id} item={d} />)}</ul>
    </>
  );
}

/** A document as the page it is, small. Reading it here also has it ready when it is opened. */
function Sheet({ item: d }: { item: Schemas["DocumentItem"] }) {
  const read = useQuery(q.document(d.id)), whole = read.data?.payload;
  const root = useMemo(() => (whole ? readDocument(whole.spec) : null), [whole]);
  return (
    <li className="leaf">
      <div className="paper" style={{ viewTransitionName: sheetName(d.id) }} aria-hidden="true" inert>{read.isPending && <Waiting what={d.title} like="words" many={5} />}{!read.isPending && !whole && <div className="nocopy"><Cut /></div>}{whole && <div className="swap"><DocumentView id={d.id} root={root} blobs={whole.blobs} brief /></div>}</div>
      <Link to="/documents/$id" params={{ id: d.id }} viewTransition>{d.title}</Link>
      <span className="small soft">{[d.room ? d.room.name ?? t("room.unnamed") : t("documents.yours"), clock(d.changed_at)].join(" · ")}</span>
    </li>
  );
}

const measured = (unit: "kilobyte" | "megabyte") => new Intl.NumberFormat(language.get(), { style: "unit", unit, maximumFractionDigits: 1 });
const size = (bytes: number) => (bytes < 1_000_000 ? measured("kilobyte").format(bytes / 1000) : measured("megabyte").format(bytes / 1_000_000));

function Files() {
  const files = useQuery(q.files);
  return (
    <>
      <ReadNotice error={files.error} what={t("read.files")} />
      {files.isPending && <Waiting what={t("read.files")} />}
      {files.data && !files.data.payload?.length && <Nothing>{t("files.none")}</Nothing>}
      <ul className="list">
        {files.data?.payload?.map((f) => (
          <li key={f.id}>
            <div className="li">
              <Paperclip className="i" aria-hidden="true" />
              <div>
                <b>{f.name}</b>
                <div className="small soft">
                  {[t(`files.kind.${f.kind}`), size(f.size), f.room ?? t("documents.yours"), clock(f.at)].join(" · ")}
                </div>
              </div>
              {f.document && (
                <Link className="b sm" to="/documents/$id" params={{ id: f.document }}>{t("files.document")}</Link>
              )}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
