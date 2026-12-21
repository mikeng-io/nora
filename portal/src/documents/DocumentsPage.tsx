import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Paperclip, Search } from "lucide-react";
import { useDeferredValue, useState } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { DocumentView } from "./render";

export function DocumentsPage({ tab }: { tab: "documents" | "files" }) {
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
  const found = useQuery({ ...q.documentSearch(query), enabled: query.length > 1, placeholderData: (prev) => prev });
  const list = query.length > 1 ? found : all;
  const items = list.data?.payload?.items ?? [];
  return (
    <>
      <div className="say" style={{ marginBottom: 16 }}>
        <Search className="i soft" aria-hidden="true" style={{ alignSelf: "center" }} />
        <label className="sr" htmlFor="doc-search">{t("documents.search")}</label>
        <input id="doc-search" className="input" style={{ border: 0, background: "none", outline: 0 }} placeholder={t("documents.search")} value={text} onChange={(e) => setText(e.target.value)} />
      </div>
      <ReadNotice error={list.error} what={t("read.documents")} shownAt={list.data ? list.dataUpdatedAt : undefined} />
      {list.data && items.length === 0 && <p className="soft">{query ? t("documents.noneFound") : t("documents.none")}</p>}
      <ul className="leaves">{items.map((d) => <Sheet key={d.id} item={d} />)}</ul>
    </>
  );
}

/** A document as the page it is, small. Reading it here also has it ready when it is opened. */
function Sheet({ item: d }: { item: Schemas["DocumentItem"] }) {
  const spec = useQuery(q.document(d.id)).data?.payload?.spec;
  return (
    <li className="leaf">
      <div className="paper" aria-hidden="true" inert>{spec && <div className="swap"><DocumentView spec={spec} /></div>}</div>
      <Link to="/documents/$id" params={{ id: d.id }} viewTransition>{d.title}</Link>
      <span className="small soft">{[d.room ?? t("documents.yours"), clock(d.updated_at)].join(" · ")}</span>
    </li>
  );
}

function size(bytes: number): string {
  const f = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
  return bytes < 1_000_000 ? `${f.format(bytes / 1000)} kB` : `${f.format(bytes / 1_000_000)} MB`;
}

function Files() {
  const files = useQuery(q.files);
  return (
    <>
      <ReadNotice error={files.error} what={t("read.files")} />
      {files.data?.payload?.length === 0 && <p className="soft">{t("files.none")}</p>}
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
