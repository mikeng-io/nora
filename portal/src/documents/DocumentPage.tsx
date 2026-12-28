import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useRouter } from "@tanstack/react-router";
import { Archive, ChevronLeft, History, MessageCircle, Presentation, Printer } from "lucide-react";
import { lazy, Suspense, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { cn } from "cn";
import { Button, buttonVariants } from "@portal/ui/button";
import type { Schemas } from "../api/client";
import { askable } from "../api/messages";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { parts, t } from "../i18n";
import { NotThere, Waiting } from "../shell/states";
import { useOwnName } from "../shell/tab";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import type { Reading } from "./address";
import { Actions, Restore } from "./Change";
import { Contents, contentsOf } from "./Contents";
import { preparing, print, usePaper } from "./paper";
import { Past } from "../blocks/shared";
import { DocumentView, readDocument } from "./render";
import { sheetName } from "./sheet";
import { slidesOf } from "./slides";
import { useRoomName } from "../shell/rooms";

const Deck = lazy(() => import("./Deck"));
/** What leads elsewhere and looks like a button. */
const LINK = cn(buttonVariants({ variant: "outline", size: "sm" }));

/** The short form of a document's id, as Nora's links have it. */
const SHORT = /^[0-9a-f]{12}$/;

export default function DocumentPage({ id, version, slide }: { id: string } & Reading) {
  const roomName = useRoomName();
  const doc = useQuery(q.document(id));
  const latest = doc.data?.payload;
  // By the short form that Nora's links give, it is only found out which document that is.
  const short = SHORT.test(id);
  const revisions = useQuery({ ...q.revisions(id), enabled: !short });
  const old = !short && version !== undefined && version !== latest?.revision;
  const past = useQuery({ ...q.revision(id, version ?? 0), enabled: old });
  const read = old ? past : doc;
  // What is being read stays as it is until the reader asks for what it has become, and goes at once when it is not there for them any more.
  const [held, setHeld] = useState<Schemas["DocumentDetail"]>(), hold = old ? undefined : latest;
  if (hold ? !held : held) setHeld(hold ?? undefined);
  const moved = !!hold && !!held && held.revision !== hold.revision;
  const d = moved ? held : latest;
  // While the newest cannot be read, the rest of what was read still says which version that is, and the room all of them are kept in.
  const listed = useQuery({ ...q.documents, enabled: old && doc.isError }).data?.payload?.items.find((i) => i.id === id);
  const history = revisions.data?.payload;
  const current = latest?.revision ?? (doc.isError && history?.complete ? Math.max(...history.items.map((r) => r.revision)) : undefined);
  const room = d ? d.room : doc.isError ? listed?.room : null;
  const shown = old ? past.data?.payload : short ? undefined : d;

  const root = useMemo(() => (shown ? readDocument(shown.spec) : null), [shown]);
  const slides = useMemo(() => (root ? slidesOf(root) : []), [root]);
  const long = root !== null && contentsOf(root).length > 0;
  const sheet = useRef<HTMLDivElement>(null);
  const paper = usePaper([id, version, slide === undefined].join()), busy = preparing.use();
  // The name of the tab is also what a saved print is called.
  useOwnName(shown?.title);

  const client = useQueryClient();
  const router = useRouter();
  const navigate = useNavigate();
  const opened = useRef(false);
  const at = (to: number | undefined, replace: boolean) => void navigate({ to: "/documents/$id", params: { id }, search: { ...(version && { version }), ...(to && { slide: to }) }, replace, viewTransition: false });
  const present = () => { opened.current = true; at(1, false); };
  // Opened from here, the slides leave no second copy of the page behind them.
  const leave = () => { if (opened.current) router.history.back(); else at(undefined, true); opened.current = false; };

  // One document has one address, so that what is ticked or read in it is the same from wherever it is opened.
  const whole = short ? latest?.id : undefined;
  useEffect(() => {
    if (!whole || whole === id) return;
    client.setQueryData(q.document(whole).queryKey, doc.data);
    void navigate({ to: "/documents/$id", params: { id: whole }, search: (now) => now, replace: true, viewTransition: false });
  }, [whole]); // eslint-disable-line react-hooks/exhaustive-deps

  const since = old && past.data?.payload ? t("document.old", { version: version, time: clock(past.data.payload.recorded_at) }) : undefined;
  return (
    <div className="in wide read">
      <Link to="/documents" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("documents.title")}
      </Link>
      {!shown && read.error && <h1>{t("read.document")}</h1>}
      <ReadNotice error={read.error} what={t("read.document")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
      {read.data?.outcome === "nothing_found" && <NotThere title={t(old ? "document.versionNotThere" : "document.notThere")}>{old && <Link data-slot="button" className={LINK} to="/documents/$id" params={{ id }}>{t("document.today")}</Link>}</NotThere>}
      {(read.isPending || (short && latest)) && <div className="docsheet waiting" role="status"><Waiting what={t("read.document")} like="words" many={9} /></div>}
      {shown && (
        <>
          <div className="meta tools">
            {room && <span className="tag">{roomName(room)}</span>}
            {!old && d && <span>{t("documents.updated", { time: clock(d.changed_at) })}</span>}
            <span className="does">
              {slides.length > 0 && <Button variant="outline" size="sm" onClick={present}><Presentation aria-hidden="true" />{t("document.present")}</Button>}
              {root && <Button variant="outline" size="sm" onClick={() => void print()}><Printer aria-hidden="true" />{t(busy ? "document.preparing" : "document.print")}</Button>}
              <span className="sr" role="status">{busy && t("document.preparing")}</span>
              {d && askable.document(d) && <Button variant="outline" size="sm" onClick={() => askAbout({ kind: "document", id: d.id, label: shown.title })}><MessageCircle aria-hidden="true" />{t("document.ask")}</Button>}
            </span>
            {!old && d && <Actions of={{ ...d, state: latest!.state }} />}
          </div>
          <Past value={old}>
          <div className={long ? "reading long" : "reading"}>
            {root && <Contents root={root} sheet={sheet} />}
            <div>
              {since && (
                <div className="note old" role="status"><History className="i" aria-hidden="true" /><span>{since}</span><Link data-slot="button" className={LINK} to="/documents/$id" params={{ id }}>{t("document.today")}</Link>{latest?.state === "active" && <Restore of={latest} version={version} done={() => void navigate({ to: "/documents/$id", params: { id }, viewTransition: false })} />}</div>
              )}
              {!old && latest?.state === "archived" && (
                <div className="note old" role="status"><Archive className="i" aria-hidden="true" /><span>{t("document.archived")}</span><Restore of={{ ...d!, state: "archived" }} /></div>
              )}
              <div ref={sheet} className={old ? "docsheet past" : "docsheet"} data-paper={paper || undefined} style={{ viewTransitionName: sheetName(id) }}><DocumentView id={id} root={root} blobs={shown.blobs} /></div>
              {moved && <p className="renewed" role="status"><span>{t("document.moved")}</span><Button size="sm" onClick={() => setHeld(hold)}>{t("document.showIt")}</Button></p>}
            </div>
            <div className="side">
              <section className="blk">
                <h2>{t("document.versions")}</h2>
                <ReadNotice error={revisions.error} what={t("document.versions")} />
                {revisions.isPending && <Waiting what={t("document.versions")} />}
                <ol className="line">
                  {revisions.data?.payload?.items.map((r) => {
                    const today = r.revision === current;
                    return (
                      <li key={r.revision} style={{ "--k": "18px" } as CSSProperties}>
                        <Link className="ev" to="/documents/$id" params={{ id }} search={today ? {} : { version: r.revision }} aria-current={r.revision === (old ? version : d?.revision) || undefined}>
                          <div>
                            <div>{t("document.version", { version: r.revision })}</div>
                            <div className="small soft">{parts([t(r.author === "nora" ? "document.byNora" : "document.byPerson"), clock(r.recorded_at)])}</div>
                          </div>
                          {today && <span className="tag">{t("document.current")}</span>}
                        </Link>
                      </li>
                    );
                  })}
                </ol>
                {revisions.data?.payload?.complete === false && <p className="small soft">{t("read.partly")}</p>}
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
