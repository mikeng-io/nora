import { useQuery } from "@tanstack/react-query";
import { Link, Navigate } from "@tanstack/react-router";
import { ArrowLeft, Check } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { panel, type Price, type Rates } from "../api/panel";
import { useOnlyHere } from "../shell/onlyHere";
import { nameOf } from "../shell/people";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle } from "../you/keyboard";
import { useChange } from "./change";
import { Box, Shown } from "./dash";
import { DataTable, type Column } from "./DataTable";
import { priceName } from "./names";
import { Head, Is, rate } from "./parts";
import { useCameFrom } from "./view";
import { p } from "./words";

/** Where one model's price is. */
export const addressOfPrice = (model: string) => `/panel/prices/${priceName(model)}`;
const PARTS = ["input", "cached", "output"] as const;
const costs = (of: Rates) => PARTS.map((part) => rate(of[part], of.currency));
const free = (of: Rates) => PARTS.every((part) => Number(of[part]) === 0);
/** A price in one line. */
export const inShort = (of: Rates) => (free(of) ? p("price.flat") : costs(of).join(" · "));
/** Which kind of price holds now. */
const kindOf = ({ list_price: listed, price }: Price): Which | null => (!price ? null : listed ? "listed" : free(price) ? "flat" : "own");
/** Where a price comes from, by a word. */
const Source = ({ of }: { of: Price }) => (of.price ? <Is mood="ok">{p(`price.${kindOf(of)!}`)}</Is> : <Is mood="soft">{p("use.unpriced")}</Is>);

/** The three rates of a price as columns, of which a model without a price has none. */
const rates = <Row,>(of: (row: Row) => Rates | null, sorts = false): Column<Row>[] => PARTS.map((part) => ({ id: part, name: p(`price.${part}`), number: true, cell: (row) => of(row) && rate(of(row)![part], of(row)!.currency), ...(sorts && { by: (row: Row) => of(row) && Number(of(row)![part]) }) }));

/** What each model costs that was used, with what is not priced first: that is what a sum lacks. */
export function Prices() {
  const read = useQuery(panel.prices), columns: Column<Price>[] = [
    { id: "name", name: p("price.model"), names: true, cell: (of) => of.id, by: (of) => of.id }, ...rates<Price>((of) => of.price, true), { id: "source", name: p("price.source"), cell: (of) => <Source of={of} />, by: kindOf },
  ];
  return (
    <Box size={12} title={p("price.title")} note={p("price.per")}>
      <Shown read={read} what={p("read.prices")} high={180} none={p("price.none")}>{({ items }) => {
        return <DataTable alone label={p("price.title")} columns={columns} rows={[...items].sort((a, b) => Number(!!a.price) - Number(!!b.price) || a.id.localeCompare(b.id))} id={(of) => of.id} to={(of) => addressOfPrice(of.id)} short={(of) => ({ says: of.price && inShort(of.price), value: <Source of={of} /> })} />;
      }}</Shown>
      <p className="cp-price small soft">{p("use.priceNote")}</p>
    </Box>
  );
}

// The way back has the month and the order of the page that it leads back to.
const Back = () => <Link to={"/panel/usage" as never} search={useCameFrom("/panel/usage") as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p("page.usage")}</Link>;
/** One model's price at its own address: what holds, what its maker lists, and what is to hold instead. */
export function PricePage({ model }: { model: string }) {
  const read = useQuery(panel.prices), items = read.data?.payload?.items ?? [], one = items.find((x) => priceName(x.id) === model);
  // The log knows a price by the name that it stands under, which may be no model of the list: that leads on to one that has it, and what is saved there goes to the name that is shown.
  const under = one ? undefined : items.find((x) => priceName(x.set_as) === model);
  if (under) return <Navigate to={addressOfPrice(under.id) as never} replace />;
  if (!one) return <><Back /><Head title={p("price.title")} /><Held read={read} what={p("read.prices")} many={3}>{() => <p className="soft">{p("price.unknown")}</p>}</Held></>;
  const { listed, price, own, set_as: as } = one, now = kindOf(one), asOf = Date.parse(read.data!.when);
  return (
    <>
      <Back />
      <Head title={one.id} lede={p("price.lede")}><Source of={one} /></Head>
      <div className="cp-one-way">
        <div>
          {(price ?? listed) && <DataTable alone label={p("price.now")} columns={[{ id: "source", name: p("price.source"), names: true, cell: (r: Held) => r.name }, ...rates<Held>((r) => r.rates)]} rows={[
            ...(now && now !== "listed" ? [{ id: "set", name: p(`price.${now}`), rates: price! }] : []), ...(listed ? [{ id: "listed", name: p("price.listed"), rates: listed }] : []),
          ]} id={(r) => r.id} short={(r) => ({ says: inShort(r.rates) })} />}
          {as !== one.id && <p className="soft">{p("price.setAs", { name: as })}</p>}
          <Set key={one.id} of={one} later={own.some((x) => begins(x) > asOf)} />
        </div>
        {own.length > 0 && <aside><h2>{p("price.changed")}</h2><ul className="cp-set-here">{own.map((x) => <li key={x.since}><b>{inShort(x.price)}</b><span className="small soft">{x.since ? p(begins(x) > asOf ? "price.from" : "price.since", { when: clock(x.since) }) : p("price.always")}</span>{x.set_at && <span className="small soft">{x.set_by ? p("set.by", { when: clock(x.set_at), name: nameOf(x.set_by) }) : p("set.at", { when: clock(x.set_at) })}</span>}</li>)}</ul></aside>}
      </div>
    </>
  );
}

/** One price of a model as its page tells it. */
type Held = { id: string; name: string; rates: Rates };
/** From when one counts: from ever, where it is for every call on record. */
const begins = ({ since }: Price["own"][number]) => (since ? Date.parse(since) : -Infinity);

const WAYS = ["listed", "flat", "own"] as const;
type Which = (typeof WAYS)[number];
type When = "now" | "all";
type Meant = { which: Which; when: When; currency: string } & Record<(typeof PARTS)[number], string>;
const NUMBER = /^\d{1,9}([.,]\d{1,12})?$/;
/** A number as it is sent. For tokens from the cache none is needed: they cost what the others do then. */
const amountOf = (it: Meant, part: (typeof PARTS)[number]) => (part === "cached" && !it.cached.trim() ? it.input : it[part]).trim().replace(",", ".");
/** As it holds now, in the fields. Where nothing was set the list price holds, or no price where its maker lists none. */
const heldBy = (of: Price): Meant => ({
  which: kindOf(of) ?? "listed", when: of.own.length === 1 && !of.own[0]!.since ? "all" : "now",
  ...(kindOf(of) === "own" ? of.price! : { currency: (of.price ?? of.listed)?.currency ?? "USD", input: "", cached: "", output: "" }),
});

/** The list price or, without one, no price; nothing at all; or a price of its own. Nothing is set before it was said what follows, and saved. */
function Set({ of, later }: { of: Price; /** Whether one is set that counts only later. */ later: boolean }) {
  const [meant, setMeant] = useState<(Meant & { seen: string; /** Whether somebody chose for which calls. */ chose: boolean }) | null>(null), [saved, setSaved] = useState(false), [checked, setChecked] = useState(false), id = useId(), form = useRef<HTMLFormElement>(null);
  const held = heldBy(of), now = meant ?? held, { which, when, currency } = now;
  const { ask, busy, noted, says, forget } = useChange(({ reason }) => (reason === "stale_revision" ? null : undefined), true);
  useOnlyHere(!!meant);
  // What was pressed is gone once it is saved or left, so the keyboard goes back to what is chosen.
  const open = useRef<Which | null>(null), took = useRef(false);
  useEffect(() => { if (open.current && !meant) settle(form.current?.querySelectorAll<HTMLElement>("[role=radio]")[WAYS.indexOf((!saved && held.which) || open.current)]);
    // So is what took a later price back.
    else if (meant && took.current) settle(form.current?.querySelector<HTMLElement>("[role=radio][aria-checked=true]"));
    took.current = false;
    open.current = meant?.which ?? null; }, [meant, saved, held.which]);
  /** The very same price, by what stands in the fields or, `sent`, by what of it is sent: "1.50" is 1.5 then. */
  const same = (it: Meant, sent = false) => it.which === held.which && (it.which !== "own" || (sent ? it.currency.trim().toUpperCase() === held.currency && PARTS.every((k) => NUMBER.test(amountOf(it, k)) && Number(amountOf(it, k)) === Number(held[k])) : (["currency", ...PARTS] as const).every((k) => it[k] === held[k])));
  // While one is set that counts later there is always something to save, for that is taken back with it.
  const holds = (it: Meant, sent = false) => !later && same(it, sent) && (it.which === "listed" || it.when === held.when), meanwhile = !!meant && meant.seen !== of.revision;
  // Somebody else did just that, or an answer that never came was a yes: there is nothing left to save. It is looked at once for what was read, and not while somebody types on.
  const [read, setRead] = useState(of.revision);
  if (read !== of.revision && !busy) { setRead(of.revision); if (meant && holds(meant, true)) setMeant(null); }
  const put = (more: Partial<Meant>) => {
    const next = { ...now, ...more }, chose = "when" in more || !!meant?.chose;
    // What is on record is never priced anew unless somebody chose that for this very price.
    if (!chose) next.when = same(next) && !later ? held.when : "now";
    forget();
    setSaved(false);
    setMeant(holds(next) ? null : { ...next, chose, seen: meant?.seen ?? of.revision });
  };
  const leave = () => { forget(); setChecked(false); setMeant(null); };
  const amount = (part: (typeof PARTS)[number]) => amountOf(now, part);
  const wrong = { currency: !/^[A-Za-z]{3}$/.test(currency.trim()), input: !NUMBER.test(amount("input")), cached: !!now.cached.trim() && !NUMBER.test(amount("cached")), output: !NUMBER.test(amount("output")) }, faulty = which === "own" && Object.values(wrong).some(Boolean);
  const to: Rates = which === "flat" ? { currency: (of.listed ?? of.price)?.currency ?? "USD", input: "0", cached: "0", output: "0" } : { currency: currency.trim().toUpperCase(), input: amount("input"), cached: amount("cached"), output: amount("output") };
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!meant || busy) return;
    if (faulty) { setChecked(true); return document.getElementById(`${id}-${(["currency", ...PARTS] as const).find((k) => wrong[k])}`)?.focus(); }
    const { revision } = of;
    const came = await ask(which === "listed" ? { kind: "unset_price", subject: of.id, revision } : { kind: "set_price", subject: of.id, price: to, applies: when === "all" ? "every_call" : "from_now", revision });
    if (came?.outcome === "complete") { setChecked(false); setMeant(null); setSaved(true); }
  };
  const field = (part: "currency" | (typeof PARTS)[number], name: string, more: object) => (
    <div className="cp-asks"><label htmlFor={`${id}-${part}`}>{name}</label><Input id={`${id}-${part}`} autoComplete="off" readOnly={busy} value={now[part]} aria-invalid={(checked && wrong[part]) || undefined} aria-describedby={checked && wrong[part] ? `${id}-${part}-wrong` : undefined} onChange={(e) => put({ [part]: e.target.value })} {...more} />{checked && wrong[part] && <p id={`${id}-${part}-wrong`} className="small danger" role="alert">{p(part === "currency" ? "price.noCurrency" : "price.noNumber")}</p>}</div>
  );
  return (
    <form ref={form} className="blk cp-prices" onSubmit={(e) => void save(e)} onKeyDown={(e) => { if (e.key === "Escape" && meant) leave(); }}>
      <h2 id={`${id}-what`}>{p("price.what")}</h2>
      <Ways labelled={`${id}-what`} held={busy} value={which} onChoose={(to) => put({ which: to })} all={[
        ["listed", p(of.listed ? "price.toListed" : "price.toNone"), p(of.listed ? "price.toListedNote" : "price.toNoneNote")], ["flat", p("price.toFlat"), p("price.toFlatNote")], ["own", p("price.toOwn"), p("price.toOwnNote")],
      ]} />
      {later && !meant && <p className="note"><span>{p("price.laterThere")} <Button type="button" variant="link" size="sm" onClick={() => { took.current = true; put({}); }}>{p("price.takeLater")}</Button></span></p>}
      {which === "own" && <div className="cp-rates">
        {field("currency", p("price.currency"), { maxLength: 3, autoCapitalize: "characters", spellCheck: false })}
        {field("input", p("price.input"), { inputMode: "decimal", maxLength: 22 })}
        {field("cached", p("price.cached"), { inputMode: "decimal", maxLength: 22, placeholder: p("price.asInput") })}
        {field("output", p("price.output"), { inputMode: "decimal", maxLength: 22 })}
      </div>}
      {which !== "listed" && <><h3 id={`${id}-when`}>{p("price.when")}</h3><Ways labelled={`${id}-when`} held={busy} value={when} onChoose={(to) => put({ when: to })} all={[["now", p("price.fromNow"), p("price.fromNowNote")], ["all", p("price.forAll"), p("price.forAllNote")]]} /></>}
      {meant && (
        <div className="cp-ask swap">
          <p role="status">
            {meanwhile && <b>{p(!of.price ? "price.meanwhileNone" : of.list_price ? "price.meanwhileBack" : "price.meanwhile", { now: of.price ? inShort(of.price) : "" })} </b>}
            {which === "listed" ? p(of.listed ? "price.willList" : "price.willNone") : which === "flat" ? p(when === "all" ? "price.willFlatAll" : "price.willFlat") : faulty ? p("price.fill") : p(when === "all" ? "price.willOwnAll" : "price.willOwn", { input: rate(to.input, to.currency), cached: rate(to.cached, to.currency), output: rate(to.output, to.currency) })}{later && when === "now" && which !== "listed" && !faulty && <> {p("price.takesLater")}</>}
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
const Ways = <T extends string>({ labelled, held, value, all, onChoose }: { labelled: string; held: boolean; value: T; all: [T, name: ReactNode, note: ReactNode][]; onChoose: (to: T) => void }) => (
  <RadioGroup aria-labelledby={labelled} readOnly={held} value={value} onValueChange={(to) => onChoose(to as T)}>
    {all.map(([to, name, note]) => <label key={to} className="cp-way-of"><RadioGroupItem value={to} /><span>{name}<span className="small soft">{note}</span></span></label>)}
  </RadioGroup>
);
