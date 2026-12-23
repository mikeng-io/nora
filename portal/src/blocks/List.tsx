import { ArrowUpRight, Check, CircleDashed, Clock, Phone, X } from "lucide-react";
import { use, useEffect, useMemo, useRef, useState } from "react";
import { checklistKey } from "../../../app/src/components/documents/checklist-state";
import { telHref } from "../../../app/src/components/documents/contact-phone";
import { ownStorage } from "../conversation/unsent";
import { parts as together, t, tn } from "../i18n";
import { store } from "../shell/store";
import { writtenDay } from "../time";
import { ANSWERS, type Answer, type Props } from "./blocks";
import { Inside, Out, Past, Photo, Reading } from "./shared";
import { lineKeys, lineText, readLines, takeOver, tickKey, writeLines, type Kept } from "./ticks";

type Row = Extract<Props<"List">, { rows: unknown }>["rows"][number];

/** Counts the ticks made on this page, so that the same list on a slide and on the sheet agree. */
const made = store(0);

/** Ticks are the reader's own, kept in this browser under who they are and nowhere else. */
function useTicks(title: string | undefined, kept: Kept | undefined, groups: { title: string; note?: string | undefined; rows: Row[] }[]) {
  const { id, ticks } = use(Reading);
  const past = use(Past);
  const said = JSON.stringify(groups.flatMap((g) => g.rows.filter((r) => r.tick).map((r) => [lineText(r, g), r.title])));
  const pairs = useMemo(() => JSON.parse(said) as [string, string][], [said]);
  const lines = useMemo(() => lineKeys(pairs.map(([all]) => all)), [pairs]);
  // A card's ticks are its message's. It gets no document id: that one also says when its charts are drawn.
  const of = ticks ?? id;
  const key = of && kept ? tickKey(of, kept.at) : null;
  const read = () => {
    // What a card kept by position had no message's name on it, so it is not known which card it was.
    if (id && key) {
      // Nor is a tick by position taken over to words that the list has twice: it is not known whose it was.
      const words = pairs.map(([, w]) => w), one = lines.map((l, i) => (words.indexOf(words[i]!) === words.lastIndexOf(words[i]!) ? l : null));
      takeOver(ownStorage, checklistKey(id, title, words), key, one, kept!.alone);
    }
    return readLines(ownStorage, key);
  };
  const [ticked, setTicked] = useState(read);
  const turn = made.use();
  useEffect(() => { if (key) setTicked(read()); }, [key, lines, turn]); // eslint-disable-line react-hooks/exhaustive-deps
  const lost = useRef(false);
  const flip = (i: number) => {
    const line = lines[i]!, on = !ticked.has(line);
    // From what the device holds, so that another tab's ticks stay. A device that keeps nothing still
    // shows the tick while the page is open.
    const held = lost.current ? ticked : readLines(ownStorage, key);
    // A tick in the document as it is now forgets those of lines it no longer has.
    const next = new Set(past ? held : lines.filter((l) => held.has(l)));
    if (on) next.add(line);
    else next.delete(line);
    setTicked(next);
    const wrote = writeLines(ownStorage, key, next) ? readLines(ownStorage, key) : null;
    lost.current = !wrote || wrote.size !== next.size || ![...next].every((l) => wrote.has(l));
    if (!lost.current) made.set(turn + 1);
  };
  return { done: lines.filter((l) => ticked.has(l)).length, count: lines.length, ticked: (i: number) => ticked.has(lines[i]!), flip };
}

const ANSWER = { yes: Check, maybe: Clock, no: X, none: CircleDashed };

/** Rows, and what each holds decides how it looks. */
export function List({ props }: { props: Props<"List"> }) {
  const inside = use(Inside);
  const groups = "groups" in props ? props.groups : [{ title: "", note: undefined, rows: props.rows }];
  const seats = "groups" in props ? props.seats : undefined;
  const all = groups.flatMap((g) => g.rows);
  const { done, count, ticked, flip } = useTicks(props.title, (props as { kept?: Kept }).kept, groups);
  const nth = new Map(all.filter((r) => r.tick).map((r, i) => [r, i]));
  const answered = (a: Answer) => all.filter((r) => r.answer === a).length;
  // Who is not coming takes no seat.
  const taken = (rows: Row[]) => rows.filter((r) => r.answer !== "no").length;
  const told = together([
    count > 0 && t("block.ticked", { done, all: count }),
    !!seats && groups.length > 1 && t("block.seats", { taken: taken(all), seats: seats * groups.length }),
    ...("groups" in props ? ANSWERS : []).map((a) => answered(a) > 0 && tn(`block.answered.${a}`, answered(a))),
  ]);
  return (
    <div className="bk-list">
      {(props.title || told) && (
        <p className="bk-top">
          {props.title && <b dir="auto">{props.title}</b>}
          <span className="small soft" role={count ? "status" : undefined}>{count > 0 && <span className="short">{t("block.of", { value: done, max: count })}</span>}<span className={count > 0 ? "long" : undefined}>{told}</span></span>
          {count > 0 && <svg className="ring" viewBox="0 0 24 24" data-all={done === count || undefined} aria-hidden="true"><circle cx="12" cy="12" r="10" /><circle cx="12" cy="12" r="10" pathLength={1} style={{ strokeDashoffset: 1 - done / count }} /></svg>}
        </p>
      )}
      <div className={"groups" in props ? "bk-groups" : undefined}>
        {groups.map((g, i) => (
          <div key={i} className={"groups" in props && !inside ? "bk-panel" : undefined}>
            {"groups" in props && <p className="bk-top"><b dir="auto">{g.title}</b>{seats && <span className="small soft">{t("block.seats", { taken: taken(g.rows), seats })}</span>}</p>}
            {g.note && <p className="small soft" dir="auto">{g.note}</p>}
            {seats && taken(g.rows) > seats ? <p className="small danger">{tn("block.over", taken(g.rows) - seats)}</p> : null}
            <ul>{g.rows.map((r, j) => <li key={j}><Item row={r} ticked={ticked(nth.get(r)!)} flip={() => flip(nth.get(r)!)} /></li>)}</ul>
          </div>
        ))}
      </div>
    </div>
  );
}

function Item({ row: r, ticked, flip }: { row: Row; ticked: boolean; flip: () => void }) {
  const Icon = r.answer && ANSWER[r.answer];
  const call = r.call && telHref(r.call);
  const Whole = r.tick ? "label" : "div";
  const besides = [r.role, r.answer === "maybe" || r.answer === "no" ? t(`block.answer.${r.answer}`) : null, r.read && t("block.readOn", { date: writtenDay(r.read) }), r.note].filter(Boolean);
  return (
    <Whole className="bk-row" dir="auto">
      {r.tick && <input type="checkbox" checked={ticked} onChange={flip} />}
      {r.picture && <span className="bk-thumb"><Photo of={r.picture} /></span>}
      {Icon && <span className="bk-answer" data-answer={r.answer} role="img" aria-label={t(`block.answer.${r.answer!}`)}><Icon className="i" aria-hidden="true" /></span>}
      <span>
        {r.link ? <Out href={r.link}>{r.title}</Out> : <span className="say-it">{r.title}</span>}
        {besides.length > 0 && <span className="small soft">{besides.join(" · ")}</span>}
      </span>
      {r.who && <span className="tag">{r.who}</span>}
      {r.call && (call ? <a className="b sm" href={call} aria-label={t("block.call", { name: r.title, phone: r.call })}><Phone className="i" aria-hidden="true" /><bdi dir="ltr">{r.call}</bdi></a> : <bdi dir="ltr">{r.call}</bdi>)}
      {r.link && <ArrowUpRight className="i soft" aria-hidden="true" />}
    </Whole>
  );
}
