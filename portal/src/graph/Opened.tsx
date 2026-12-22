import { Link } from "@tanstack/react-router";
import { ArrowRight, Film, MessageCircle, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { refers } from "../api/messages";
import type { GraphRow } from "../api/proposed";
import { askAbout } from "../conversation/state";
import { t, tn, type MessageKey } from "../i18n";
import type { Knot, Link as Edge } from "./model";
import { clock } from "../time";
import { storyOf } from "./story";
import { quoted, useRowWords, wordsOf } from "./words";

const FEW = 9;

/** A row that is read: its words in the middle, what it rests on before it and what came of it after. The threads of the picture run between them. */
export function Opened({ knot, open, tell, close }: { knot: Knot; open: (k: Knot) => void; /** Missing when there is no picture to tell it on. */ tell?: (k: Knot) => void; close: () => void }) {
  const r = knot.row;
  const words = useRowWords();
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => title.current?.focus({ preventScroll: true }), [knot]);
  const before = knot.before.map((l) => ({ l, k: l.from })).sort((a, b) => (a.k.t ?? 0) - (b.k.t ?? 0));
  const after = knot.after.map((l) => ({ l, k: l.to })).sort((a, b) => (r.kind === "entity" ? -1 : 1) * ((a.k.t ?? 0) - (b.k.t ?? 0)));
  const facts = [words.how(r), words.ended(r)].filter(Boolean);
  return (
    <section className="gread" aria-label={t("graph.reading")} onKeyDown={(e) => { if (e.key === "Escape") (e.stopPropagation(), close()); }}>
      <Side key={`b${r.id}`} name="graph.restsOn" rows={before} open={open} />
      <div className="gmid">
        <div className="gself swap" key={r.id}>
          <i className="gpin" data-pin={r.id} />
          <p className="gkind">{words.what(r)}</p>
          <h2 ref={title} tabIndex={-1} className={quoted(r) ? "quoted" : undefined}>{quoted(r) ? t("graph.quote", { words: r.text! }) : wordsOf(r)}</h2>
          {r.at && <p className="small soft">{words.when(r)}</p>}
          {facts.map((f) => <p key={f} className="small">{f}</p>)}
          {knot.about.length > 0 && (
            <div className="gabout">
              {r.kind !== "item" && <span className="small soft">{t("graph.about")}</span>}
              {knot.about.map((k) => <button key={k.row.id} className="chip" onClick={() => open(k)}>{wordsOf(k.row)}</button>)}
            </div>
          )}
          <div className="gacts">
            {r.page && <PageLink page={r.page} />}
            {tell && storyOf(knot).length > 3 && <button className="b sm" onClick={() => tell(knot)}><Film className="i" aria-hidden="true" />{t("graph.tellThis")}</button>}
            {refers && <button className="b sm" onClick={() => askAbout({ kind: "row", id: r.id, label: r.text ?? "" })}><MessageCircle className="i" aria-hidden="true" />{t("graph.ask")}</button>}
          </div>
        </div>
        <Side key={`a${r.id}`} name={r.form === "person" || r.form === "nora" ? "graph.didAndSaid" : r.kind === "entity" ? "graph.concerns" : "graph.cameOfIt"} {...(r.state === "open" && { none: "graph.notYet" as const })} rows={after} open={open} />
      </div>
      <button className="ib gclose" onClick={close} aria-label={t("graph.close")}><X className="i" aria-hidden="true" /></button>
    </section>
  );
}

const LINE: Record<Edge["as"], MessageKey | null> = { cites: null, answers: "graph.line.answers", draws_on: "graph.line.drawsOn", rests_on: null, serves: "graph.line.serves", closed_by: "graph.line.closed", about: null };

function Side({ name, none, rows, open }: { name: MessageKey; none?: MessageKey; rows: { l: Edge; k: Knot }[]; open: (k: Knot) => void }) {
  const words = useRowWords();
  const [most, setMost] = useState(FEW);
  // That nothing is there to show is not said: it could be there for somebody else.
  if (!rows.length && !none) return <div className="gside none" />;
  const row = ({ l, k }: { l: Edge; k: Knot }, i: number): ReactNode => (
    <li key={k.row.id + l.as} style={{ "--n": Math.min(i, 9) } as React.CSSProperties}>
      <button className="gto" onClick={() => open(k)}>
        <i className="gpin" data-pin={k.row.id} />
        <span className={quoted(k.row) ? "quoted" : undefined}>{quoted(k.row) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k.row)}</span>
        <span className={k.row.state === "open" ? "small will-t" : "small soft"}>{[LINE[l.as] ? t(LINE[l.as]!) : words.what(k.row), words.ended(k.row) ?? (k.row.at && clock(k.row.at))].filter(Boolean).join(" · ")}</span>
      </button>
    </li>
  );
  return (
    <div className="gside">
      <h3>{t(name)}</h3>
      {rows.length === 0 && none && <p className="small soft">{t(none)}</p>}
      <ol>{rows.slice(0, most).map(row)}</ol>
      {rows.length > most && <button className="b sm gmore" onClick={() => setMost(most + 30)}>{tn("graph.more", rows.length - most)}</button>}
    </div>
  );
}

const PAGE: Record<NonNullable<GraphRow["page"]>["kind"], MessageKey> = { thread: "graph.openThread", person: "graph.openPerson", room: "graph.openRoom", document: "graph.openDocument", place: "graph.openPlace" };

function PageLink({ page: { kind, id } }: { page: NonNullable<GraphRow["page"]> }) {
  const words = <>{t(PAGE[kind])}<ArrowRight className="i" aria-hidden="true" /></>;
  if (kind === "place") return <Link className="b pri sm" to="/circle" search={{ place: id }} viewTransition>{words}</Link>;
  const to = { thread: "/threads/$id", person: "/people/$id", room: "/rooms/$id", document: "/documents/$id" } as const;
  return <Link className="b pri sm" to={to[kind]} params={{ id }} viewTransition>{words}</Link>;
}
