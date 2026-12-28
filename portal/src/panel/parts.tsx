import { ArrowUpRight, Check, CircleDashed, CirclePause, CircleQuestionMark, KeyRound, LoaderCircle, Server, TriangleAlert, X, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import type { Spent, Standing } from "../api/panel";
import { inLanguage } from "../i18n";
import { secure } from "../shell/secure";
import { Title } from "./title";
import { en, p, type Word } from "./words";

/** The head of a page: what it is, what it answers, and what is chosen for all of it. */
export const Head = ({ title, lede, children }: { title: ReactNode; lede?: ReactNode; children?: ReactNode }) => (
  <div className="top">
    <div>
      <Title>{title}</Title>
      {lede && <p className="soft">{lede}</p>}
    </div>
    {children}
  </div>
);

/** An address that a service gave, for whoever has to do something there. One that no browser should open is there to read, and leads nowhere. */
export const ToService = ({ address, children }: { address: string; children: ReactNode }) => secure(address)
  ? <a className="cp-go" href={address} target="_blank" rel="noreferrer">{children}<ArrowUpRight className="i" aria-hidden="true" /></a>
  : <span className="small soft cp-raw">{p("con.unsafe", { address })}</span>;

export type Mood = "ok" | "bad" | "soft";
/** How something is, by a mark and a word and never by its colour alone. */
export function Is({ mood, mark: Mark = mood === "ok" ? Check : mood === "bad" ? TriangleAlert : CircleDashed, children }: { mood: Mood; mark?: LucideIcon; children: ReactNode }) {
  return <span className={mood === "ok" ? "st sent" : mood === "bad" ? "st refused" : "st soft"}><Mark aria-hidden="true" />{children}</span>;
}
const STANDS: Record<Standing, [Mood, LucideIcon?]> = {
  connected: ["ok"], needs_you: ["bad"], waiting: ["bad"], not_working: ["bad", X], partly: ["soft", TriangleAlert], connecting: ["soft", LoaderCircle], paused: ["soft", CirclePause], unknown: ["soft", CircleQuestionMark], not_set_up: ["soft"], no_key: ["bad"], unused: ["soft", KeyRound], unwatched: ["soft", Server], yet: ["soft"],
};
export function Stands({ state }: { state: Standing }) {
  const [mood, mark] = STANDS[state];
  return <Is mood={mood} {...(mark && { mark })}>{p(`state.${state}`)}</Is>;
}
/** Whether it is as it should be: it works, somebody wants it so, or that nobody knows how it is is no fault. */
export const well = (state: Standing) => state === "connected" || state === "paused" || state === "not_set_up" || state === "unused" || state === "unwatched" || state === "yet";
/** Whether somebody has to do something there. */
export const needs = (state: Standing) => state === "needs_you" || state === "waiting" || state === "no_key";

const weight = (state: Standing) => (needs(state) || state === "not_working" ? 0 : state === "connected" || state === "unwatched" || state === "yet" ? 2 : state === "not_set_up" || state === "unused" ? 3 : 1);
/** Those that need somebody first, then what else is not as it should be, and what is not there last. */
export const byNeed = <T extends { state: Standing }>(all: T[]) => [...all].sort((a, b) => weight(a.state) - weight(b.state));

/** One thing to choose from a list. */
export function Choice<T extends string>({ label, value, items, onChoose, onOpen, named = false }: { label: string; value: T; items: { value: T; label: string }[]; onChoose: (to: T) => void; onOpen?: () => void; /** Whether what is chosen says what it is of: "Result: any". */ named?: boolean }) {
  return (
    <Select items={items} value={value} onValueChange={(to) => { if (to !== null) onChoose(to); }} onOpenChange={(open) => { if (open) onOpen?.(); }}>
      <SelectTrigger aria-label={label}><SelectValue>{named ? (to: T) => p("did.filter", { of: label, is: items.find((i) => i.value === to)?.label ?? to }) : undefined}</SelectValue></SelectTrigger>
      <SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}</SelectItem>)}</SelectContent>
    </Select>
  );
}

/** Whether there is anything to show. A zero is something. */
export const has = (it: ReactNode) => it !== null && it !== undefined && it !== false && it !== "";
/** What is known, by its name; what is not is left out. */
export const Facts = ({ all }: { all: [string, ReactNode][] }) => <dl className="told">{all.map(([name, value]) => has(value) && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;

const short = inLanguage((l) => new Intl.NumberFormat(l, { notation: "compact", maximumSignificantDigits: 3 })), full = inLanguage((l) => new Intl.NumberFormat(l));
const MONEY = inLanguage((l) => (l === "en" ? "en-HK" : l)), purse = (currency: string, digits?: number) => new Intl.NumberFormat(MONEY(), { style: "currency", currency, ...(digits !== undefined && { minimumFractionDigits: digits, maximumFractionDigits: digits }) }), digitsOf = (currency: string) => purse(currency).resolvedOptions().maximumFractionDigits ?? 2;
/** An amount of money. One that is too small for its currency is not nothing, and is said to be small. */
export function money(amount: number, currency: string) { const least = 10 ** -digitsOf(currency); return amount > 0 && amount < least / 2 ? p("use.under", { amount: purse(currency).format(least) }) : purse(currency).format(amount); }
/** The same at a line of a chart, with as many digits as tell it from the next, `step` further. */
export const moneyAt = (amount: number, currency: string, step: number) => purse(currency, Math.max(digitsOf(currency), step.toFixed(9).replace(/0+$/, "").split(".")[1]!.length)).format(amount);
/** What a million tokens cost. A price is a decimal number as text, and may be a small part of a cent. */
export const rate = (amount: string, currency: string) => new Intl.NumberFormat(MONEY(), { style: "currency", currency, minimumFractionDigits: 2, maximumFractionDigits: 6 }).format(Number(amount));
const seconds = inLanguage((l) => new Intl.NumberFormat(l, { style: "unit", unit: "second", unitDisplay: "short", maximumFractionDigits: 1 }));
const share = inLanguage((l) => new Intl.NumberFormat(l, { style: "percent" }));
/** A large number in a few digits: "2.4M". */
export const few = (n: number) => short().format(n);
export const counted = (n: number) => full().format(n);
export const took = (s: number) => seconds().format(s < 10 ? s : Math.round(s));
export const part = (of: number, all: number) => share().format(all ? of / all : 0);

/** How many tokens, or that nobody told. */
export const told = (n: number | null) => (n === null ? <span className="soft">{p("use.unknown")}</span> : few(n));
export const tokensOf = ({ input, output }: Pick<Spent, "input" | "output">) => (input === null || output === null ? null : input + output);
/** A number that leaves something out says so beside it. */
const NotWhole = () => <span className="small soft">{` ${p("use.part")}`}</span>;
/** How many tokens some calls took together. */
export const Tokens = ({ of }: { of: Spent }) => { const all = tokensOf(of); return <>{told(all)}{all !== null && of.untold > 0 && <NotWhole />}</>; };
/** What it cost, as far as its models have a price and their providers told what they took. `alone`: what is missing is said beside it. */
export function Cost({ of: { cost, unpriced, untold, calls }, alone = false }: { of: Spent; alone?: boolean }) {
  if (cost.length) return <>{cost.map((c) => money(c.amount, c.currency)).join(" + ")}{!alone && unpriced + untold > 0 && <NotWhole />}</>;
  return <span className="soft">{p(unpriced || !calls ? "use.unpriced" : untold ? "use.unknown" : "use.unpriced")}</span>;
}

/** What a job is called. One the panel has no word for has the name Nora gives it. */
export function jobName(job: string) { const key = `job.${job}`; return key in en ? p(key as Word) : job; }
