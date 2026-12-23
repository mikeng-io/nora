import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useRouter } from "@tanstack/react-router";
import { ChevronLeft, History, MessageCircle, Paperclip, Presentation, Printer } from "lucide-react";
import { lazy, Suspense, useMemo, useRef, type CSSProperties } from "react";
import { refers } from "../api/messages";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { NotThere, Waiting } from "../shell/states";
import { useOwnName } from "../shell/tab";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import type { Reading } from "./address";
import { Contents, contentsOf } from "./Contents";
import { preparing, print, usePaper } from "./paper";
import { Past } from "../blocks/shared";
import { DocumentView, readDocument } from "./render";
import { sheetName } from "./sheet";
import { slidesOf } from "./slides";

const Deck = lazy(() => import("./Deck"));

export default function DocumentPage({ id, version, slide }: { id: string } & Reading) {
  const doc = useQuery(q.document(id));
  const revisions = useQuery(q.revisions(id));
  const files = useQuery(q.files);
  const d = doc.data?.payload;
  const old = version !== undefined && version !== d?.revision;
  const past = useQuery({ ...q.revision(id, version ?? 0), enabled: old });
  const read = old ? past : doc;
  const shown = read.data?.payload;
  const own = files.data?.payload?.filter((f) => f.document === id) ?? [];

  const root = useMemo(() => (shown ? readDocument(shown.spec) : null), [shown]);
  const slides = useMemo(() => (root ? slidesOf(root) : []), [root]);
  const long = root !== null && contentsOf(root).length > 0;
  const sheet = useRef<HTMLDivElement>(null);
  const paper = usePaper([id, version, slide === undefined].join()), busy = preparing.use();
  // The name of the tab is also what a saved print is called.
  useOwnName(shown?.title);

  const router = useRouter();
  const navigate = useNavigate();
  const opened = useRef(false);
  const at = (to: number | undefined, replace: boolean) => void navigate({ to: "/documents/$id", params: { id }, search: { ...(version && { version }), ...(to && { slide: to }) }, replace, viewTransition: false });
  const present = () => { opened.current = true; at(1, false); };
  // Opened from here, the slides leave no second copy of the page behind them.
  const leave = () => { if (opened.current) router.history.back(); else at(undefined, true); opened.current = false; };

  const since = old && past.data?.payload ? t("document.old", { version: version, time: clock(past.data.payload.recorded_at) }) : undefined;
  return (
    <div className="in wide read">
      <Link to="/documents" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("documents.title")}
      </Link>
      <ReadNotice error={read.error} what={t("read.document")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
      {read.data?.outcome === "nothing_found" && <NotThere>{t(old ? "document.versionNotThere" : "document.notThere")}{old && <> <Link className="b sm" to="/documents/$id" params={{ id }}>{t("document.today")}</Link></>}</NotThere>}
      {read.isPending && <div className="docsheet waiting" role="status"><Waiting what={t("read.document")} like="words" many={9} /></div>}
      {shown && (
        <>
          <div className="meta tools">
            {d?.room && <span className="tag">{d.room.name ?? t("room.unnamed")}</span>}
            {!old && d && <span>{t("documents.updated", { time: clock(d.changed_at) })}</span>}
            <span className="does">
              {slides.length > 0 && <button type="button" className="b sm" onClick={present}><Presentation className="i" aria-hidden="true" />{t("document.present")}</button>}
              {root && <button type="button" className="b sm" onClick={() => void print()}><Printer className="i" aria-hidden="true" />{t(busy ? "document.preparing" : "document.print")}</button>}
              <span className="sr" role="status">{busy && t("document.preparing")}</span>
              {refers && <button type="button" className="b sm" onClick={() => askAbout({ kind: "document", id, label: shown.title })}><MessageCircle className="i" aria-hidden="true" />{t("document.ask")}</button>}
            </span>
          </div>
          <Past value={old}>
          <div className={long ? "reading long" : "reading"}>
            {root && <Contents root={root} sheet={sheet} />}
            <div>
              {since && (
                <p className="note old" role="status"><History className="i" aria-hidden="true" /><span>{since}</span><Link className="b sm" to="/documents/$id" params={{ id }}>{t("document.today")}</Link></p>
              )}
              <div ref={sheet} className={old ? "docsheet past" : "docsheet"} data-paper={paper || undefined} style={{ viewTransitionName: sheetName(id) }}><DocumentView id={id} root={root} blobs={shown.blobs} /></div>
            </div>
            <div className="side">
              {own.length > 0 && (
                <section className="blk">
                  <h2>{t("files.tab")}</h2>
                  <ul className="list">
                    {own.map((f) => (
                      <li key={f.id}>
                        <div className="li">
                          <Paperclip className="i" aria-hidden="true" />
                          <div><b>{f.name}</b><div className="small soft">{clock(f.at)}</div></div>
                        </div>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              <section className="blk">
                <h2>{t("document.versions")}</h2>
                <ReadNotice error={revisions.error} what={t("document.versions")} />
                {revisions.isPending && <Waiting what={t("document.versions")} />}
                <ol className="line">
                  {revisions.data?.payload?.items.map((r) => {
                    const today = r.revision === d?.revision;
                    return (
                      <li key={r.revision} style={{ "--k": "18px" } as CSSProperties}>
                        <Link className="ev" to="/documents/$id" params={{ id }} search={today ? {} : { version: r.revision }} aria-current={(old ? r.revision === version : today) || undefined}>
                          <div>
                            <div>{t(r.author === "nora" ? "document.byNora" : "document.byPerson")}</div>
                            <div className="small soft">{clock(r.recorded_at)}</div>
                          </div>
                          {today && <span className="tag">{t("document.current")}</span>}
                        </Link>
                      </li>
                    );
                  })}
                </ol>
              </section>
            </div>
          </div>
          {slide !== undefined && slides.length > 0 && (
            <Suspense><Deck id={id} blobs={shown.blobs} name={shown.title} note={since} slides={slides} at={Math.min(slide, slides.length) - 1} go={(to) => at(to + 1, true)} leave={leave} /></Suspense>
          )}
          </Past>
        </>
      )}
    </div>
  );
}
