import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, MessageCircle, Paperclip } from "lucide-react";
import type { CSSProperties } from "react";
import { refers } from "../api/messages";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { DocumentView } from "./render";
import { sheetName } from "./sheet";

export default function DocumentPage({ id }: { id: string }) {
  const doc = useQuery(q.document(id));
  const revisions = useQuery(q.revisions(id));
  const files = useQuery(q.files);
  const d = doc.data?.payload;
  const own = files.data?.payload?.filter((f) => f.document === id) ?? [];
  return (
    <div className="in wide">
      <Link to="/documents" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("documents.title")}
      </Link>
      <ReadNotice error={doc.error} what={t("read.document")} />
      {doc.data?.outcome === "nothing_found" && <p className="soft">{t("document.notThere")}</p>}
      {d && (
        <>
          <div className="meta" style={{ marginTop: 0, marginBottom: 16 }}>
            {d.room && <span className="tag">{d.room}</span>}
            <span>{t("documents.updated", { time: clock(d.updated_at) })}</span>
            {refers && <button className="b sm" style={{ marginLeft: "auto" }} onClick={() => askAbout({ kind: "document", id, label: d.title })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("document.ask")}
            </button>}
          </div>
          <div className="reading">
            <div className="docsheet" style={{ viewTransitionName: sheetName(id) }}><DocumentView of={d} /></div>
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
                <ol className="line">
                  {revisions.data?.payload?.items.map((r) => (
                    <li key={r.revision} style={{ "--k": "14px" } as CSSProperties}>
                      <div className="ev">
                        <div>
                          <div>{t(r.written_by === "nora" ? "document.byNora" : "document.byPerson")}</div>
                          <div className="small soft">{clock(r.recorded_at)}</div>
                        </div>
                        {r.revision === d.revision && <span className="tag">{t("document.current")}</span>}
                      </div>
                    </li>
                  ))}
                </ol>
              </section>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
