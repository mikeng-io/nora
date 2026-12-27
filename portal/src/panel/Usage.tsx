import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { panel, SPANS, SPLITS, type Span, type Spent, type Split } from "../api/panel";
import { Chart } from "../blocks/Chart";
import { t, type MessageKey } from "../i18n";
import { en } from "../i18n/en";
import { OneOf } from "../shell/OneOf";
import { Held } from "../threads/ReadNotice";
import { dayOfDate, onDay, writer, writtenDay } from "../time";
import { Cost, counted, Head, part, Sheet, tokensOf, told } from "./parts";
import { p, pn } from "./words";

/** What a job is called. One the portal has no word for has the name Nora gives it. */
export function jobName(job: string) { const key = `manage.nora.job.${job}`; return key in en ? t(key as MessageKey) : job; }
const month = writer({ month: "long", year: "numeric" });

/** What her model calls took, split one way at a time. */
export function UsagePage() {
  const [split, setSplit] = useState<Split>("job"), [span, setSpan] = useState<Span>("week"), read = useQuery(panel.usage(split, span));
  const named = ({ id, name }: { id: string; name: string | null }) => (split === "job" ? jobName(id) : split === "day" ? writtenDay(id, true) : split === "group" ? (name ?? t("room.unnamed")) : id);
  const numbers = (s: Spent) => [<>{counted(s.calls)}{s.untold > 0 && s.untold < s.calls && <span className="small soft">{` ${pn("use.without", s.untold)}`}</span>}</>, told(s.input), told(s.cached), told(s.output), <Cost of={s} />];
  const columns = (first: string) => [{ name: first }, ...(["calls", "in", "cached", "out", "cost"] as const).map((c) => ({ name: p(`use.${c}`), number: true }))];
  return (
    <>
      <Head title={p("page.usage")} lede={p("lede.usage")}><OneOf label={p("use.span")} value={span} onChoose={setSpan} items={SPANS.map((s) => ({ value: s, label: p(`use.span.${s}`) }))} /></Head>
      <Held read={read} what={p("read.usage")} many={6} none={p("use.none")}>{({ items, total, days, private: privately }) => (
        <div aria-busy={read.isPlaceholderData}>
          <dl className="cp-sums">
            <div><dt>{p("use.tokens")}</dt><dd>{told(tokensOf(total))}</dd>{!!total.input && total.cached !== null && <dd className="small soft">{p("use.cachedShare", { share: part(total.cached, total.input) })}</dd>}</div>
            <div><dt>{p("use.calls")}</dt><dd>{counted(total.calls)}</dd>{total.untold > 0 && <dd className="small soft">{pn("use.untold", total.untold)}</dd>}</div>
            <div><dt>{p("use.cost")}</dt><dd><Cost of={total} alone /></dd>{total.unpriced > 0 && <dd className="small soft">{p("use.notWhole")}</dd>}</div>
          </dl>
          {days.length > 1 && <section className="blk"><Chart props={{ kind: "line", caption: p("use.perDay"), data: days.map((d) => ({ label: writtenDay(d.day), value: Number(d.tokens.toPrecision(3)) })) }} /></section>}
          <section className="blk">
            <header className="cp-split"><h2>{p("use.split")}</h2><OneOf label={p("use.split")} value={split} onChoose={setSplit} items={SPLITS.map((s) => ({ value: s, label: p(`use.split.${s}`) }))} /></header>
            <Sheet label={p("page.usage")} columns={columns(p(`use.split.${split}`))} rows={items.map((i) => ({ id: i.id, cells: [named(i), ...numbers(i)] }))} />
          </section>
          {privately.length > 0 && (
            <section className="blk">
              <h2>{p("use.private")}</h2>
              <p className="soft">{p("use.privateNote")}</p>
              <Sheet label={p("use.private")} columns={columns(p("use.month"))} rows={privately.map((m) => ({ id: m.month, cells: [month().format(onDay(dayOfDate(`${m.month}-15`))), ...numbers(m)] }))} />
            </section>
          )}
        </div>
      )}</Held>
    </>
  );
}
