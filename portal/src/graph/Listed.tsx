import { Search, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { GraphKind } from "../api/proposed";
import { t, tn } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { matching } from "../shell/records";
import { Mark } from "./Mark";
import type { Graph, Knot } from "./model";
import { quoted, useRowWords, wordsOf } from "./words";

const PAGE = 60;
export const KINDS = ["intention", "claim", "aggregate", "item"] as const satisfies readonly GraphKind[];

/** Everything in the picture as a list, newest first, for whoever would rather read, search or listen. */
export function Listed({ graph, open, close }: { graph: Graph; open: (k: Knot) => void; /** Missing when there is no picture to go back to. */ close?: () => void }) {
  const [kind, setKind] = useState<GraphKind | null>("intention");
  const [text, setText] = useState("");
  const [most, setMost] = useState(PAGE);
  const words = useRowWords();
  const found = useMemo(() => {
    const rows = graph.knots.filter((k) => !kind || k.row.kind === kind).reverse().map((k) => ({ k, name: wordsOf(k.row), note: k.row.by?.name ?? "" }));
    return matching(rows, text).map((r) => r.k);
  }, [graph, kind, text]);
  return (
    <Glaze className="glist" role="region" aria-label={t("graph.list")} onKeyDown={(e: React.KeyboardEvent) => { if (e.key === "Escape" && close) (e.stopPropagation(), close()); }}>
      <div className="glisth">
        <h2>{t("graph.list")}</h2>
        {close && <button className="ib" onClick={close} aria-label={t("graph.closeList")}><X className="i" aria-hidden="true" /></button>}
      </div>
      {!close && <p className="soft" role="status">{t("graph.cannotDraw")}</p>}
      <div className="search">
        <Search className="i" aria-hidden="true" />
        <input className="input" autoFocus={!!close && matchMedia("(hover: hover)").matches} aria-label={t("graph.search")} placeholder={t("graph.search")} value={text} onChange={(e) => (setText(e.target.value), setMost(PAGE))} />
      </div>
      <div className="gkinds" role="group" aria-label={t("graph.kinds")}>
        {KINDS.map((k) => <button key={k} className="chip" aria-pressed={kind === k} onClick={() => (setKind(kind === k ? null : k), setMost(PAGE))}><Mark kind={k} />{t(`graph.kind.${k}`)}</button>)}
      </div>
      <ul className="list">
        {found.slice(0, most).map((k) => (
          <li key={k.row.id}>
            <button className="li" onClick={() => open(k)}>
              <Mark kind={k.row.kind} row={k.row} />
              <div>
                <span>{quoted(k.row) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k.row)}</span>
                <div className="small soft">{[words.what(k.row), words.ended(k.row) ?? words.when(k.row)].join(" · ")}</div>
              </div>
            </button>
          </li>
        ))}
      </ul>
      {found.length === 0 && <p className="small soft">{t("graph.nothingFound")}</p>}
      {found.length > most && <button className="b sm" onClick={() => setMost(most + PAGE)}>{tn("graph.more", found.length - most)}</button>}
    </Glaze>
  );
}
