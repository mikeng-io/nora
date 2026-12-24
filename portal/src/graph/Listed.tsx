import { Search, X } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import type { HoldingKind } from "../api/holdings";
import { t, tn } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { matching } from "../shell/records";
import { FARTHEST, type Held } from "./holdings";
import { Mark } from "./Mark";
import type { Knot } from "./model";
import { quoted, useRowWords, Words, wordsOf } from "./words";

const PAGE = 60;
export const KINDS = ["intention", "claim", "aggregate", "item"] as const satisfies readonly HoldingKind[];

/** Everything in the picture as a list, newest first, for whoever would rather read, search or listen. */
export function Listed({ held, kinds, open, close }: { held: Held; kinds: readonly HoldingKind[]; open: (k: Knot) => void; /** Missing when there is no picture to go back to. */ close?: () => void }) {
  const graph = held.graph.use(), came = useDeferredValue(held.came.use()), back = held.back.use();
  const [kind, setKind] = useState<HoldingKind | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [text, setText] = useState("");
  const [most, setMost] = useState(PAGE);
  const words = useRowWords();
  const rows = useMemo(() => graph.knots.filter((k) => !kind || k.row.kind === kind).reverse(), [graph, kind]);
  const found = useMemo(() => {
    if (!text.trim()) return rows;
    // A note is found by all it says, not only by its name, and a row whose words are not here yet by whom it is about.
    return matching(rows.map((k) => ({ k, name: k.read ? wordsOf(k) : "", note: [k.row.summary, k.row.text, ...k.row.people.map((p) => p.name)].filter(Boolean).join(" ") })), text).map((r) => r.k);
  }, [rows, text, text && came]); // eslint-disable-line react-hooks/exhaustive-deps
  const shown = found.slice(0, most);
  // Whoever has the list is about to search in it.
  useEffect(() => held.hers(), [held]);
  // The next ones, too, so they are there when one gets to them.
  useEffect(() => held.say(found.slice(0, most + PAGE)), [held, found, most]);
  // Where the search box does not take the keyboard by itself, the list does: what had it is hidden behind the list.
  const [writes] = useState(() => !!close && matchMedia("(hover: hover)").matches);
  useEffect(() => { if (close && !writes) heading.current?.focus(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <Glaze className="glist" role="region" aria-label={t("graph.list")} onKeyDown={(e: React.KeyboardEvent) => { if (e.key === "Escape" && close) (e.stopPropagation(), close()); }}>
      <div className="glisth">
        <h2 ref={heading} tabIndex={-1}>{t("graph.list")}</h2>
        {close && <button className="ib" onClick={close} aria-label={t("graph.closeList")}><X className="i" aria-hidden="true" /></button>}
      </div>
      {!close && <p className="soft" role="status">{t("graph.cannotDraw")}</p>}
      <div className="search">
        <Search className="i" aria-hidden="true" />
        <input className="input" autoFocus={writes} aria-label={t("graph.search")} aria-describedby="glistpart" placeholder={t("graph.search")} value={text} onChange={(e) => (setText(e.target.value), setMost(PAGE))} />
      </div>
      <p className="small soft" id="glistpart">{t("graph.listPart")}</p>
      <div className="gkinds" role="group" aria-label={t("graph.kinds")}>
        {kinds.map((k) => <button key={k} className="chip" aria-pressed={kind === k} onClick={() => (setKind(kind === k ? null : k), setMost(PAGE))}><Mark kind={k} />{t(`graph.kind.${k}`)}</button>)}
      </div>
      <ul className="list">
        {shown.map((k) => (
          <li key={k.row.id}>
            <button className="li" onClick={() => open(k)}>
              <Mark kind={k.row.kind} row={k.row} />
              <div>
                <span className={quoted(k) ? "quoted" : undefined}><Words k={k} /></span>
                <div className="small soft">{[words.what(k.row), words.ended(k.row) ?? words.when(k.row)].join(" · ")}</div>
              </div>
            </button>
          </li>
        ))}
      </ul>
      {found.length === 0 && text.trim() && <p className="small soft">{t("graph.nothingFound")}</p>}
      {found.length > most ? <button className="b sm" onClick={() => setMost(most + PAGE)}>{tn("graph.more", found.length - most)}</button>
        : graph.since > -FARTHEST && <button className="b sm" aria-disabled={back} onClick={() => held.earlier(graph.since)}>{t(back ? "graph.readingOlder" : "graph.older")}</button>}
    </Glaze>
  );
}
