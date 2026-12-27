import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { known } from "../api/client";
import { panel, type Price, type Rates } from "../api/panel";
import { nowMs } from "../now";
import { useOnlyHere } from "../shell/onlyHere";
import { nameOf } from "../shell/people";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle } from "../you/keyboard";
import { useChange } from "./change";
import { Box, Shown } from "./dash";
import { Head, Is, rate } from "./parts";
import { byOf, Sheet } from "./Sheet";
import { useSorts } from "./sort";
import { p } from "./words";

/** A model's name may have a slash in it. */
export const addressOfPrice = (model: string) => `/panel/usage/${encodeURIComponent(model)}`;
const PARTS = ["input", "cached", "output"] as const;
const costs = (of: Rates) => PARTS.map((part) => rate(of[part], of.currency));
const free = (of: Rates) => PARTS.every((part) => Number(of[part]) === 0);
/** Where a price comes from, by a word. */
const Source = ({ of: { source, price } }: { of: Price }) => (source === null ? <Is mood="soft">{p("use.unpriced")}</Is> : <Is mood="ok">{p(source === "listed" ? "price.listed" : free(price!) ? "price.flat" : "price.own")}</Is>);

/** What each model costs that was used, with what is not priced first: that is what a sum lacks. */
export function Prices() {
  const read = useQuery(panel.prices), columns = [{ name: p("price.model"), by: "name" }, ...PARTS.map((part) => ({ name: p(`price.${part}`), number: true, by: part })), { name: p("price.source"), by: "source" }], sorts = useSorts(byOf(columns), true);
  return (
    <Box size={12} title={p("price.title")} note={p("price.per")}>
      <Shown read={read} what={p("read.prices")} high={180} none={p("price.none")}>{({ items }) => (
        <Sheet label={p("price.title")} columns={columns} sorts={sorts} rows={[...items].sort((a, b) => Number(!!a.price) - Number(!!b.price) || a.id.localeCompare(b.id)).map((of) => ({
          id: of.id, cells: [<Link to={addressOfPrice(of.id) as never} className="cp-go">{of.id}<ArrowRight className="i" aria-hidden="true" /></Link>, ...(of.price ? costs(of.price) : PARTS.map(() => "")), <Source of={of} />], is: { name: of.id, source: of.source, ...Object.fromEntries(PARTS.map((part) => [part, of.price && Number(of.price[part])])) },
        }))} />
      )}</Shown>
      <p className="cp-price small soft">{p("use.priceNote")}</p>
    </Box>
  );
}

const Back = () => <Link to={"/panel/usage" as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p("page.usage")}</Link>;
/** One model's price at its own address: what holds, what its maker lists, and what is to hold instead. */
export function PricePage({ model }: { model: string }) {
  const read = useQuery(panel.prices), one = read.data?.payload?.items.find((x) => x.id === model);
  if (!one) return <><Back /><Head title={p("price.title")} /><Held read={read} what={p("read.prices")} many={3}>{() => <p className="soft">{p("price.unknown")}</p>}</Held></>;
  const { listed, price, source, changed } = one;
  return (
    <>
      <Back />
      <Head title={one.id} lede={p("price.lede")}><Source of={one} /></Head>
      <div className="cp-one-way">
        <div>
          {(price ?? listed) && <Sheet label={p("price.now")} columns={[{ name: p("price.source") }, ...PARTS.map((part) => ({ name: p(`price.${part}`), number: true }))]} rows={[
            ...(source === "set" ? [{ id: "set", cells: [p(free(price!) ? "price.flat" : "price.own"), ...costs(price!)] }] : []), ...(listed ? [{ id: "listed", cells: [p("price.listed"), ...costs(listed)] }] : []),
          ]} />}
          <Set key={one.id} of={one} />
        </div>
        {changed && <aside><h2>{p("price.changed")}</h2><p className="soft">{changed.by ? p("set.by", { when: clock(changed.at), name: nameOf(changed.by) }) : p("set.at", { when: clock(changed.at) })}</p><p className="soft">{changed.valid_from ? p("price.since", { when: clock(changed.valid_from) }) : p("price.always")}</p></aside>}
      </div>
    </>
  );
}

const WAYS = ["listed", "flat", "own"] as const;
type Which = (typeof WAYS)[number];
type When = "now" | "all";
type Meant = { which: Which | null; when: When; currency: string } & Record<(typeof PARTS)[number], string>;
const NUMBER = /^\d{1,9}([.,]\d{1,9})?$/;
/** As it holds now, in the fields. */
const heldBy = ({ source, price, listed, changed }: Price): Meant => ({
  which: source === "listed" ? "listed" : source === "set" ? (free(price!) ? "flat" : "own") : null, when: changed && !changed.valid_from ? "all" : "now",
  ...(source === "set" && !free(price!) ? price! : { currency: (price ?? listed)?.currency ?? "USD", input: "", cached: "", output: "" }),
});

/** The list price, nothing at all, or a price of its own. Nothing is set before it was said what follows, and saved. */
function Set({ of }: { of: Price }) {
  const [meant, setMeant] = useState<(Meant & { seen: string }) | null>(null), [saved, setSaved] = useState(false), [checked, setChecked] = useState(false), id = useId(), form = useRef<HTMLFormElement>(null);
  const held = heldBy(of), now = meant ?? held, { which, when, currency } = now;
  const { ask, busy, noted, says, forget } = useChange(({ reason }) => (reason === "stale_revision" ? null : undefined), true);
  useOnlyHere(!!meant);
  // What was pressed is gone once it is saved or left, so the keyboard goes back to what is chosen.
  const open = useRef<Which | null>(null);
  useEffect(() => { if (open.current && !meant) settle(form.current?.querySelectorAll<HTMLElement>("[role=radio]")[WAYS.indexOf((!saved && held.which) || open.current)]); open.current = meant?.which ?? null; }, [meant, saved, held.which]);
  const holds = (it: Meant) => it.which === held.which && (it.which === "listed" || (it.when === held.when && (it.which === "flat" || (["currency", ...PARTS] as const).every((k) => it[k] === held[k])))), meanwhile = !!meant && meant.seen !== of.revision;
  // Somebody else did just that, or an answer that never came was a yes: there is nothing left to save.
  if (meanwhile && !busy && holds(meant)) setMeant(null);
  const put = (more: Partial<Meant>) => {
    const next = { ...now, ...more };
    forget();
    setSaved(false);
    setMeant(holds(next) ? null : { ...next, seen: meant?.seen ?? of.revision });
  };
  const leave = () => { forget(); setChecked(false); setMeant(null); };
  const amount = (part: (typeof PARTS)[number]) => (part === "cached" && !now.cached.trim() ? now.input : now[part]).trim().replace(",", ".");
  const wrong = { currency: !/^[A-Za-z]{3}$/.test(currency.trim()), input: !NUMBER.test(amount("input")), cached: !!now.cached.trim() && !NUMBER.test(amount("cached")), output: !NUMBER.test(amount("output")) }, faulty = which === "own" && Object.values(wrong).some(Boolean);
  const to: Rates = which === "flat" ? { currency: (of.listed ?? of.price)?.currency ?? "USD", input: "0", cached: "0", output: "0" } : { currency: currency.trim().toUpperCase(), input: amount("input"), cached: amount("cached"), output: amount("output") };
  /** From when what was asked for counts: from the first time that just this was. Sent again after no answer it is the very same, or Nora would not know it for what she may have done. */
  const first = useRef<{ what: string; from: string } | null>(null);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!meant || !which || busy) return;
    if (faulty) { setChecked(true); return document.getElementById(`${id}-${(["currency", ...PARTS] as const).find((k) => wrong[k])}`)?.focus(); }
    const revision = of.revision, what = JSON.stringify([to, revision]);
    if (first.current?.what !== what) first.current = { what, from: new Date(nowMs()).toISOString() };
    const came = await ask(which === "listed" ? { kind: "unset_price", subject: of.id, revision } : { kind: "set_price", subject: of.id, price: to, valid_from: when === "all" ? null : first.current.from, revision });
    if (came && known(came)) first.current = null;
    if (came?.outcome === "complete") { setChecked(false); setMeant(null); setSaved(true); }
  };
  const field = (part: "currency" | (typeof PARTS)[number], name: string, more: object) => (
    <div className="cp-asks"><label htmlFor={`${id}-${part}`}>{name}</label><Input id={`${id}-${part}`} autoComplete="off" readOnly={busy} value={now[part]} aria-invalid={(checked && wrong[part]) || undefined} aria-describedby={checked && wrong[part] ? `${id}-${part}-wrong` : undefined} onChange={(e) => put({ [part]: e.target.value })} {...more} />{checked && wrong[part] && <p id={`${id}-${part}-wrong`} className="small danger" role="alert">{p(part === "currency" ? "price.noCurrency" : "price.noNumber")}</p>}</div>
  );
  return (
    <form ref={form} className="blk cp-prices" onSubmit={(e) => void save(e)} onKeyDown={(e) => { if (e.key === "Escape" && meant) leave(); }}>
      <h2 id={`${id}-what`}>{p("price.what")}</h2>
      <Ways labelled={`${id}-what`} held={busy} value={which} onChoose={(to) => put({ which: to })} all={[
        ["listed", p("price.toListed"), p(of.listed ? "price.toListedNote" : "price.notListed"), !of.listed], ["flat", p("price.toFlat"), p("price.toFlatNote")], ["own", p("price.toOwn"), p("price.toOwnNote")],
      ]} />
      {which === "own" && <div className="cp-rates">
        {field("currency", p("price.currency"), { maxLength: 3, autoCapitalize: "characters", spellCheck: false })}
        {field("input", p("price.input"), { inputMode: "decimal", maxLength: 19 })}
        {field("cached", p("price.cached"), { inputMode: "decimal", maxLength: 19, placeholder: p("price.asInput") })}
        {field("output", p("price.output"), { inputMode: "decimal", maxLength: 19 })}
      </div>}
      {which !== null && which !== "listed" && <><h3 id={`${id}-when`}>{p("price.when")}</h3><Ways labelled={`${id}-when`} held={busy} value={when} onChoose={(to) => put({ when: to })} all={[["now", p("price.fromNow"), p("price.fromNowNote")], ["all", p("price.forAll"), p("price.forAllNote")]]} /></>}
      {meant && (
        <div className="cp-ask swap">
          <p role="status">
            {meanwhile && <b>{p(of.source === "set" ? "price.meanwhile" : "price.meanwhileBack", { now: of.price ? costs(of.price).join(" · ") : "" })} </b>}
            {which === "listed" ? p("price.willList") : which === "flat" ? p(when === "all" ? "price.willFlatAll" : "price.willFlat") : faulty ? p("price.fill") : p(when === "all" ? "price.willOwnAll" : "price.willOwn", { input: rate(to.input, to.currency), cached: rate(to.cached, to.currency), output: rate(to.output, to.currency) })}
          </p>
          {says}
          {!noted && <div><Button type="submit" size="sm" disabled={busy}>{p(meanwhile ? "set.allTheSame" : "do.save")}</Button><Button type="button" variant="ghost" size="sm" onClick={leave}>{p("do.leave")}</Button></div>}
        </div>
      )}
      <p role="status" className="small cp-saved">{saved && !meant && <><span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>{says}</>}</p>
    </form>
  );
}

/** One of a few, each with what it means. */
const Ways = <T extends string>({ labelled, held, value, all, onChoose }: { labelled: string; held: boolean; value: T | null; all: [T, name: ReactNode, note: ReactNode, off?: boolean][]; onChoose: (to: T) => void }) => (
  <RadioGroup aria-labelledby={labelled} readOnly={held} value={value ?? ""} onValueChange={(to) => onChoose(to as T)}>
    {all.map(([to, name, note, off]) => <label key={to} className="cp-way-of" data-off={off || undefined}><RadioGroupItem value={to} disabled={off ?? false} /><span>{name}<span className="small soft">{note}</span></span></label>)}
  </RadioGroup>
);
