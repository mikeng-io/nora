import { Link } from "@tanstack/react-router";
import { ArrowRight, Film, MessageCircle, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { askable } from "../api/messages";
import { askAbout } from "../conversation/state";
import { t, tn, type MessageKey } from "../i18n";
import { useNames } from "../shell/people";
import { beyond, threadName } from "../threads/called";
import { useAsks } from "../threads/data";
import { Evidence, type Seen } from "../threads/Evidence";
import { Note } from "../threads/Note";
import { Sent, Shots, shotsOf, useLarge } from "../threads/sent";
import { useRoomName } from "../shell/rooms";
import { clock } from "../time";
import { labelOf } from "../you/profile";
import { tiesOf } from "./Card";
import { cutOf, type Held } from "./holdings";
import { NORA, type Knot, type Link as Edge } from "./model";
import { storyOf } from "./story";
import { noted, quoted, saidOf, useRowWords, Words, wordsOf } from "./words";

const FEW = 6;
/** How many messages of a conversation are shown before all are asked for. */
const TALK = 6;
/** How many of the rows one further on have their words read before somebody goes there. */
const BEYOND = 50;
/** Words of more letters than this are read and not glanced at: as a heading they would fill the screen and hide what came with them. */
const LONG = 160;

/** A row that is read: its words in the middle, what it rests on before it and what came of it after. The threads of the picture run between them. */
export function Opened({ held, knot, known, stands, open, tell, close }: { held: Held; knot: Knot; /** Whether it was read by itself just now. */ known: boolean; /** Whether there is a picture yet: before that nobody can say what came of it. */ stands: boolean; open: (k: Knot) => void; /** Missing when there is no picture to tell it on. */ tell?: (k: Knot) => void; close: () => void }) {
  const r = knot.row;
  const words = useRowWords(), names = useNames(), roomName = useRoomName(), asks = useAsks();
  const title = useRef<HTMLHeadingElement>(null);
  const page = useRef<HTMLElement>(null);
  useEffect(() => title.current?.focus({ preventScroll: true }), [knot]);
  // Each row is read from its top, however far down the one before it was read.
  useEffect(() => { page.current!.scrollTop = 0; }, [r.id]);
  const came = held.came.use();
  const under = knot.before.map((l) => ({ l, k: l.from })).sort((a, b) => a.k.t - b.k.t);
  // The messages of a conversation are what it is, not what it rests on.
  const talk = r.form === "exchange", said = talk ? under.filter(({ l }) => l.as === "cites") : [], before = under.filter((o) => !said.includes(o));
  const after = knot.after.map((l) => ({ l, k: l.to })).sort((a, b) => b.k.t - a.k.t);
  const partOf = [...new Map(tiesOf(knot).matters.map((k) => [k.matter!.id, k.matter!])).values()].slice(0, 3);
  // Whatever fails here is said where the page says so, and asked again.
  useEffect(() => { if (!known) held.one(r.id).catch(() => {}); held.follow(knot, 1).catch(() => {}); }, [held, knot, r.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const beside = [...under, ...after].map((o) => o.k);
    held.say(beside);
    held.say(beside.flatMap((k) => [...k.before.map((l) => l.from), ...k.after.map((l) => l.to)]).slice(0, BEYOND), false);
  }, [held, knot, came]); // eslint-disable-line react-hooks/exhaustive-deps
  const { by } = seenOf(knot), shots = shotsOf(r.id, r.attached, { by: by ?? null, room: r.room, at: r.at }), [large, shown] = useLarge(r.id);
  const label = labelOf(r);
  const facts = [label && t("graph.states", { label, value: r.value! }), words.how(r), words.ended(r)].filter(Boolean);
  return (
    <section className="gread" ref={page} aria-label={t("graph.reading")} onKeyDown={(e) => { if (e.key === "Escape") (e.stopPropagation(), close()); }}>
      <Whence key={`b${r.id}`} rows={before} open={open} cut={cutOf(r)} />
      <div className="gmid">
        <div className="gself swap" key={r.id}>
          <i className="gpin" data-pin={r.id} />
          <p className="gkind">{words.what(r)}</p>
          <h2 ref={title} tabIndex={-1} className={quoted(knot) ? "quoted" : undefined} data-long={wordsOf(knot).length > LONG || undefined}><Words k={knot} links /></h2>
          {r.form === "message" && r.text && <Sent things={r.attached.filter((thing) => !thing.picture)} />}
          <Shots shots={shots} open={(key, from) => large(shots, key, from)} />
          {shown}
          {noted(r) && <Note note={r} name={wordsOf(knot)} />}
          <p className="small soft">{talk ? words.talked(knot) : words.when(r)}</p>
          {facts.map((f) => <p key={f} className="small">{f}</p>)}
          {(r.people.length > 0 || r.room) && (
            <div className="gabout">
              {r.kind !== "item" && !talk && <span className="small soft">{t("graph.about")}</span>}
              {r.people.map((p) => <Link key={p.id} className="chip" to="/people/$id" params={{ id: p.id }} viewTransition>{names([p])}</Link>)}
              {r.room && <Link className="chip" to="/rooms/$id" params={{ id: r.room.id }} viewTransition>{r.room.name ? roomName(r.room) : t("graph.room")}</Link>}
            </div>
          )}
          {partOf.length > 0 && (
            <div className="gabout">
              <span className="small soft">{t("graph.partOfThreads")}</span>
              {partOf.map((m) => <Link key={m.id} className="chip" to="/threads/$id" params={{ id: m.id }} viewTransition>{threadName(m)}</Link>)}
            </div>
          )}
          {said.length > 0 && <Evidence talked few={TALK} seen={said.map(({ k }) => seenOf(k))} open={(id) => open(said.find((o) => o.k.row.id === id)!.k)} />}
          <div className="gacts">
            {r.of && <button className="b sm" onClick={() => void held.one(r.of!).then((k) => k && open(k), () => {})}>{t("graph.toMessage")}</button>}
            {knot.thread && <Link className="b pri sm" to="/threads/$id" params={{ id: knot.thread }} viewTransition>{t("graph.openThread")}<ArrowRight className="i" aria-hidden="true" /></Link>}
            {tell && storyOf(knot).length > 3 && <button className="b sm" onClick={() => tell(knot)}><Film className="i" aria-hidden="true" />{t("graph.tellThis")}</button>}
            {asks(knot) && askable.row(r) && <button className="b sm" onClick={() => askAbout({ kind: "row", id: r.id, label: wordsOf(knot) })}><MessageCircle className="i" aria-hidden="true" />{t("graph.ask")}</button>}
          </div>
        </div>
        <Side key={`a${r.id}`} name="graph.cameOfIt" {...(r.state === "open" && stands && { none: "graph.notYet" as const })} rows={after} open={open} />
      </div>
      <button className="ib gclose" onClick={close} aria-label={t("graph.close")}><X className="i" aria-hidden="true" /></button>
    </section>
  );
}

/** A message as it was seen. */
const seenOf = ({ row: { id, at, by, people, form, text, attached } }: Knot): Seen =>
  ({ id, at, text: form === "media" ? null : text, sent: attached, as: "said", by: by === NORA ? "nora" : people.find((p) => p.id === by) ?? null });

const LINE: Record<Edge["as"], MessageKey | null> = { cites: null, draws_on: null, rests_on: null, serves: "graph.line.serves", closed_by: "graph.line.closed" };

type Beside = { l: Edge; k: Knot }[];
/** What it is called where it stands beside another: how it is tied to it, or what it is, and how it ended or when it was. */
const besideOf = ({ l, k }: Beside[number], words: ReturnType<typeof useRowWords>) =>
  [LINE[l.as] && k.row.state !== "disputed" ? t(LINE[l.as]!) : words.what(k.row), words.ended(k.row) ?? (k.row.at && clock(k.row.at))].filter(Boolean).join(" · ");

/** What it comes from, as it was seen. */
function Whence({ rows, open, cut }: { rows: Beside; open: (k: Knot) => void; /** Whether there may be more than one answer can name. */ cut: boolean }) {
  const words = useRowWords();
  if (!rows.length && !cut) return <div className="gside none" />;
  const seen = rows.map((r): Seen => {
    const { k } = r, { id, at, by, people, form } = k.row;
    const who = by === NORA || k.row.kind !== "item" ? "nora" as const : people.find((p) => p.id === by) ?? null;
    if ((form === "message" || form === "media") && (k.row.text || k.row.attached.length)) return { ...seenOf(k), room: k.row.room };
    return { id, at, by: form === "exchange" ? null : who, text: saidOf(k), as: "told", below: besideOf(r, words) };
  });
  return (
    <div className="gside">
      <h3>{t("seen.title")}</h3>
      <Evidence seen={seen} open={(id) => open(rows.find((r) => r.k.row.id === id)!.k)}>{cut && <p className="small soft">{t("graph.cut")}</p>}</Evidence>
    </div>
  );
}

function Side({ name, none, rows, open }: { name: MessageKey; none?: MessageKey; rows: Beside; open: (k: Knot) => void }) {
  const words = useRowWords();
  const [most, setMost] = useState(FEW);
  // That nothing is there to show is not said: it could be there for somebody else.
  if (!rows.length && !none) return <div className="gside none" />;
  const row = ({ l, k }: { l: Edge; k: Knot }, i: number): ReactNode => (
    <li key={k.row.id + l.as} style={{ "--n": Math.min(i, 9) } as React.CSSProperties}>
      <button className="gto" onClick={() => open(k)}>
        <i className="gpin" data-pin={k.row.id} />
        <span className={quoted(k) ? "quoted" : undefined}><Words k={k} /></span>
        {k.read && noted(k.row) && k.row.text && beyond(k.row, wordsOf(k)).slice(0, 1).map((says) => <span key={says} className="gsays soft">{says}</span>)}
        <span className={k.row.state === "open" ? "small will-t" : "small soft"}>{besideOf({ l, k }, words)}</span>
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
