import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowRight, BookOpenText, ChevronDown, ChevronRight, CircleQuestionMark, LoaderCircle, FileText, Image, MessageCircle, Moon, PenLine, Sparkles, SlidersHorizontal, TriangleAlert, UserPlus, Heart, type LucideIcon } from "lucide-react";
import { Link } from "@tanstack/react-router";
import { Fragment, useEffect, useId, useState } from "react";
import { Button } from "@portal/ui/button";
import { Toggle } from "@portal/ui/toggle";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import { Unserved } from "../api/client";
import { isHere, type Place } from "../api/managed";
import { panel, type Act, type Changed, type Deed, type Narrowed, type Pass, type PassItem, type SetRates, type Whose } from "../api/panel";
import { listed, parts, t } from "../i18n";
import { nowMs } from "../now";
import { nameOf } from "../shell/people";
import { onPhone } from "../shell/phone";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { calendarDay, dateOfDay, dayHeading, hourMinute, onDay } from "../time";
import { nameOfService } from "./Connections";
import { Line, Lines } from "./Line";
import { Narrow } from "./Narrow";
import { NotYet } from "./NotYet";
import { whoseChanges } from "./pages";
import { declared, valued } from "./Setting";
import { Choice, Facts, few, Head, Is, tokensOf, took } from "./parts";
import { inShort } from "./Price";
import { useOnward, useView } from "./view";
import { p, pn, type Word } from "./words";

const KINDS = ["answer", "reflection", "own", "act", "change"] as const, OUTCOMES = ["done", "silent", "failed"] as const;
/** For how many days back there is one to choose. */
const BACK = 14;
/** What stands for no choice in a list. */
const ALL = "all";
type Filter = "kind" | "group" | "outcome" | "day" | "by";
/** What an address asks for, where that is one of those there are. */
const one = <T extends string>(of: readonly T[], asked: string | undefined) => of.find((x) => x === asked);

/** Everything she did and everything that was changed, as one list, newest first. By what it is narrowed stands in its address. Whoever may manage her connections alone is told of those, and by nothing that there is more. */
export function ActivityPage({ places }: { places: Place[] }) {
  const whose = whoseChanges(places), hers = whose !== "connections", ends = OUTCOMES.filter((o) => hers || o !== "silent");
  const [view, show] = useView(), kind = hers ? one(KINDS, view.kind) : undefined, group = hers ? view.group : undefined, outcome = one(ends, view.outcome), { day, by } = view, narrowed = !!(kind || outcome || group || day || by), chosen = [kind, group, outcome, day, by].filter(Boolean).length, [more, setMore] = useState(false), rest = useId();
  const some = { ...(group && { unit: group }), ...(outcome && { outcome }), ...(day && { date: day }) } satisfies Narrowed;
  // Who changed something is asked of changes alone, and of her own doings there is nobody to name.
  const does = hers && kind !== "change" && !by, changes = !kind || kind === "change";
  const of = { ...some, ...(kind && kind !== "change" && { kind }) }, acting = does && (!kind || kind === "act"), passing = does && kind !== "act";
  const passes = useInfiniteQuery({ ...panel.passes(of), enabled: passing }), acts = useInfiniteQuery({ ...panel.acts(of), enabled: acting }), changed = useInfiniteQuery({ ...panel.changed(whose, { ...some, ...(by && { by }) }), enabled: changes });
  const reads = [...(passing ? [passes] : []), ...(acting ? [acts] : []), ...(changes ? [changed] : [])];
  // The lists are read apart. Below the last of one that goes on something of it may still be missing, so nothing older is shown before that is read.
  const upTo = Math.max(0, ...reads.filter((r) => r.hasNextPage).map((r) => { const last = r.data!.pages.flatMap((page): (Deed | Changed)[] => page.payload?.items ?? []).at(-1); return last ? Date.parse(last.at) : Infinity; }));
  // A page may be empty and the list go on all the same. Then the next one is read without being asked for, for there is nothing to look at yet.
  const on = reads.find((r) => r.hasNextPage && !r.isFetching && !r.isError && !r.data!.pages.at(-1)!.payload?.items.length)?.fetchNextPage;
  useEffect(() => void on?.());
  const rows = reads.flatMap((r): (Deed | Changed)[] => (r.data?.pages ?? []).flatMap((page): (Deed | Changed)[] => page.payload?.items ?? [])).filter((r) => Date.parse(r.at) >= upTo).sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  const waits = reads.some((r) => r.isPending) || !!on || upTo === Infinity, today = calendarDay(nowMs()), [whom, readOn] = useWhom(whose);
  // What no route serves has been answered with that, and is nothing to narrow the list to.
  const answered = reads.every((r) => r.data || r.error instanceof Unserved), noActs = useInfiniteQuery({ ...panel.acts({}), enabled: hers }).error instanceof Unserved, kinds = KINDS.filter((k) => k !== "act" || !noActs || kind === "act");
  const all = (word: string, items: { value: string; label: string }[]) => [{ value: ALL, label: word }, ...items];
  const filter = (of: Filter, value: string | undefined, word: Word, items: { value: string; label: string }[], onOpen?: () => void) => <Choice named {...(onOpen && { onOpen })} label={p(`did.${of}`)} value={value ?? ALL} onChoose={(to) => show({ [of]: to === ALL ? undefined : to })} items={all(p(word), items)} />;
  const any = () => show({ kind: undefined, group: undefined, outcome: undefined, day: undefined, by: undefined }), clear = <Button variant="ghost" onClick={any}>{p("table.clearFilters")}</Button>, phone = onPhone.use();
  const filters = <>
    {hers && filter("kind", kind, "did.kind.all", kinds.map((k) => ({ value: k, label: p(`did.kind.${k}`) })))}
    {hers && filter("group", group, "did.group.all", places.filter((x) => x.kind === "unit" && isHere(x)).map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") })))}
    {filter("outcome", outcome, "did.outcome.all", ends.map((o) => ({ value: o, label: p(`did.outcome.${o}`) })))}
    {filter("day", day, "did.day.all", Array.from({ length: BACK }, (_, i) => ({ value: dateOfDay(today - i), label: dayHeading(onDay(today - i)) })))}
    {filter("by", by, "did.by.all", by && !whom.some((w) => w.value === by) ? [...whom, { value: by, label: t("graph.somebody") }] : whom, readOn)}
  </>;
  const days = rows.reduce<{ on: number; of: typeof rows }[]>((all, row) => { const on = calendarDay(Date.parse(row.at)), last = all.at(-1); if (last?.on === on) last.of.push(row); else all.push({ on, of: [row] }); return all; }, []), refetching = reads.some((r) => r.isPlaceholderData);
  return (
    <>
      <Head title={p("page.activity")} lede={p(hers ? "lede.activity" : "lede.changes")} />
      <div className="cp-filters">
        <Toggle variant="outline" pressed={outcome === "failed"} onPressedChange={(on) => show({ outcome: on ? "failed" : undefined })}><TriangleAlert aria-hidden="true" />{p("did.failedOnly")}</Toggle>
        {phone ? <Narrow chosen={chosen} onClear={any}>{filters}</Narrow> : <>
        {/* Seen where there is no room for all of them. */}
        <Button variant="outline" className="cp-more" aria-expanded={more} aria-controls={rest} onClick={() => setMore(!more)}><SlidersHorizontal aria-hidden="true" />{chosen ? p("table.on", { name: p("table.filters"), count: chosen }) : p("table.filters")}</Button>
        <div id={rest} data-open={more || undefined}>
          {filters}
          {narrowed && clear}
        </div>
        </>}
      </div>
      {hers && by && kind !== "change" && <p className="note" role="status">{p("did.changesOnly")}</p>}
      {passing && <ReadNotice error={passes.error} what={p("read.deeds")} shownAt={passes.data && passes.dataUpdatedAt} />}
      {acting && <ReadNotice error={acts.error} what={p("read.acts")} shownAt={acts.data && acts.dataUpdatedAt} />}
      {changes && <ReadNotice error={changed.error} what={p("read.changed")} shownAt={changed.data && changed.dataUpdatedAt} />}
      {waits && !rows.length ? <Waiting what={p(hers ? "read.deeds" : "read.changed")} many={6} /> : !rows.length && answered && (narrowed ? <div className="cp-empty"><p>{p("table.none")}</p>{clear}</div> : <NotYet>{p(hers ? "did.nothing" : "did.noChange")}</NotYet>)}
      {phone ? <div className="cp-days" aria-busy={refetching}>{days.map(({ on, of }) => <Lines key={on} title={dayHeading(onDay(on))}>{of.map((row) => <li key={`${row.what} ${row.id}`}><OneLine row={row} /></li>)}</Lines>)}</div> : <div className="cp-did" data-short={!hers || undefined} aria-busy={refetching}>
        {rows.length > 0 && <div className="cp-row cp-heads" aria-hidden="true"><span>{p("did.when")}</span><span /><span>{p("did.what")}</span><span>{hers && p("did.group")}</span><span>{p("did.byHead")}</span><span className="cp-num">{hers && p("did.took")}</span><span className="cp-num">{hers && p("use.tokens")}</span><span>{p("did.outcome")}</span><span /></div>}
        {days.map(({ on, of }) => <Fragment key={on}><h2>{dayHeading(onDay(on))}</h2>{of.map((row) => <Row key={`${row.what} ${row.id}`} row={row} />)}</Fragment>)}
      </div>}
      {reads.some((r) => r.hasNextPage) && <Button variant="ghost" disabled={reads.some((r) => r.isFetchingNextPage)} onClick={() => reads.forEach((r) => void (r.hasNextPage && r.fetchNextPage()))}>{p("did.earlier")}</Button>}
    </>
  );
}

/** Whoever changed something. The newest changes name them, and the rest is read once somebody wants to choose. */
function useWhom(whose: Whose | null): [{ value: string; label: string }[], () => void] {
  const { data, hasNextPage, isFetching, isError, fetchNextPage } = useInfiniteQuery(panel.changed(whose, {})), [all, setAll] = useState(false);
  useEffect(() => { if (all && hasNextPage && !isFetching && !isError) void fetchNextPage(); });
  const who = new Map((data?.pages ?? []).flatMap((page) => page.payload?.items ?? []).flatMap(({ by }) => (by ? [[by.id, nameOf(by)] as const] : [])));
  return [[...who].map(([value, label]) => ({ value, label })), () => setAll(true)];
}

/** Where one of them stands by itself. Passes and changes are counted apart, so its address says which of the two it is. */
export const addressOfDeed = ({ what, id }: { what: "pass" | "change"; id: string }) => `/panel/activity/${what}-${encodeURIComponent(id)}`;
const MARKS: Record<NonNullable<Pass["kind"]> | Act["act"], LucideIcon> = { answer: MessageCircle, reflection: Moon, own: Sparkles, document_made: FileText, document_revised: PenLine, picture_made: Image, followed: UserPlus, liked: Heart };
/** What it was, in a word or two. How it ended stands beside it, and is not said here too. */
export const called = (row: Deed) => (row.what === "act" ? p(`did.${row.act}`) : row.kind === null ? p("did.unnamed") : p(`did.${row.kind}`));
export const whoOf = ({ by, process }: Changed) => (by ? nameOf(by) : p(process ? `did.process.${process}` : "did.atHost"));

/** The setting that was changed, while this release still has it. */
const useSetting = (id: string | null) => useQuery({ ...panel.settings, refetchOnMount: false, enabled: !!id }).data?.payload?.items.find((s) => s.id === id);
/** A change by what was changed, called as its own page calls it. */
export function ChangeLine({ of: { change, subject, group, name: said, after }, called: name = "Nora" }: { of: Changed; called?: string }) {
  const one = useSetting(change === "setting" ? subject : null);
  if (change === "version") return <>{p("change.version")}</>;
  if (change === "price" && after === null) return <>{p("change.priceBack", { what: said ?? subject })}</>;
  const way = ["connected", "disconnected", "paused", "resumed"].includes(change) || change.startsWith("credential");
  const what = change === "setting" ? (one ? declared(one).name : subject) : change === "feature" && subject === "gallery" ? t("manage.nora.feature.gallery") : way ? nameOfService(subject, said) : (said ?? subject);
  return <>{p(`change.${change}`, { what: what || name, where: group ? (group.name ?? t("room.unnamed")) : name })}</>;
}
/** Of a price all of what was set is told, and of the rest a value. */
export const isRates = (it: Changed["after"]): it is SetRates => typeof it === "object" && it !== null;
/** From what to what, in the words of what was changed. */
export function useFromTo({ change, subject, before, after }: Changed) {
  const one = useSetting(change === "setting" ? subject : null);
  // Of a setting nothing stored means that the default holds, and of a price that none was set here. Of the rest it was not told.
  if (before === after || (change !== "setting" && change !== "price" && (before === null || after === null))) return null;
  const say = (v: Changed["after"]) => (isRates(v) ? inShort(v) : v === null ? p(change === "price" ? "price.notSet" : "set.default") : valued(v, one ? declared(one) : { name: subject, about: "", choices: {}, unit: null }));
  return p("did.fromTo", { from: say(before), to: say(after) });
}

export const Ended = ({ row }: { row: Deed | Changed }) => {
  if (row.outcome === "failed") return <Is mood="bad">{p("did.outcome.failed")}</Is>;
  if (row.outcome === "silent") return <Is mood="soft">{p("did.outcome.silent")}</Is>;
  if (row.outcome === "running") return <Is mood="soft" mark={LoaderCircle}>{p("did.outcome.running")}</Is>;
  if (row.outcome === "unknown") return <Is mood="soft" mark={CircleQuestionMark}>{p("did.outcome.unknown")}</Is>;
  if (row.what !== "pass" || !row.of.sent) return <Is mood="ok">{p("did.outcome.done")}</Is>;
  const { sent } = row.of;
  return <Is mood={sent === "arrived" ? "ok" : sent === "uncertain" ? "soft" : "bad"}>{p(`did.sent.${sent}`)}</Is>;
};

const markOf = (row: Deed | Changed) => (row.what === "change" ? (row.change === "version" ? BookOpenText : SlidersHorizontal) : row.what === "act" ? MARKS[row.act] : row.kind ? MARKS[row.kind] : CircleQuestionMark);
/** One of them as a row on a phone. How long it took and what it used stand at its own page. That an act or a change was done is what its name says already, so only another end of it is told. */
function OneLine({ row }: { row: Deed | Changed }) {
  const Icon = markOf(row), change = row.what === "change" ? row : null, group = row.group && (row.group.name ?? t("room.unnamed"));
  return (
    <Line {...(row.what !== "act" && { to: addressOfDeed(row) })} media={<Icon className="i" aria-hidden="true" />} name={change ? <ChangeLine of={change} /> : called(row as Deed)}
      says={<><time dateTime={row.at}>{hourMinute(Date.parse(row.at))}</time>{[group, change && (change.by ? p("did.byWho", { name: whoOf(change) }) : whoOf(change))].filter(Boolean).map((said) => t("join.parts") + said)}{change && <MovedToo of={change} />}</>}
      value={(row.what === "pass" || row.outcome !== "done") && <Ended row={row} />} />
  );
}
function Row({ row }: { row: Deed | Changed }) {
  const pass = row.what === "pass" ? row : null, Icon = markOf(row), onward = useOnward();
  // What some calls did not tell is not in the number, so where nobody told anything there is none.
  const each = pass?.of.models.map(({ input_tokens: input, output_tokens: output }) => tokensOf({ input, output })) ?? [], tokens = each.every((n) => n === null) ? null : each.reduce<number>((a, b) => a + (b ?? 0), 0);
  const line = (
    <>
      <time dateTime={row.at}>{hourMinute(Date.parse(row.at))}</time>
      <Icon className="i" aria-hidden="true" />
      <span className="cp-what">{row.what === "change" ? <Link to={addressOfDeed(row) as never} {...onward} className="cp-over"><ChangeLine of={row} /></Link> : called(row)}{row.what === "change" && <Moved of={row} />}</span>
      <span className="soft">{row.group && (row.group.name ?? t("room.unnamed"))}</span>
      <span className="soft">{row.what === "change" && (row.by ? p("did.byWho", { name: whoOf(row) }) : whoOf(row))}</span>
      <span className="cp-num soft">{pass && took(pass.of.seconds)}</span>
      <span className="cp-num soft">{pass && (tokens === null ? p("use.unknown") : each.includes(null) ? p("did.least", { count: few(tokens) }) : few(tokens))}</span>
      <Ended row={row} />
    </>
  );
  // Of an act there is nothing more to tell, so there is nothing to open.
  if (!pass) return <div className="cp-row" data-change={row.what === "change" || undefined}>{line}{row.what === "change" ? <ChevronRight className="i" aria-hidden="true" /> : <span />}</div>;
  return (
    <Collapsible className="cp-one">
      <CollapsibleTrigger className="cp-row">{line}<ChevronDown className="i turn" aria-hidden="true" /></CollapsibleTrigger>
      <CollapsibleContent><Whole pass={pass.of} /></CollapsibleContent>
    </Collapsible>
  );
}
function Moved({ of }: { of: Changed }) {
  const says = useFromTo(of);
  return says && <span className="small soft">{says}</span>;
}

/** The same after what is said before it. */
function MovedToo({ of }: { of: Changed }) { const says = useFromTo(of); return says && <>{t("join.parts")}{says}</>; }

/** All that is told of one pass, and never what was said in it. */
function Whole({ pass }: { pass: PassItem }) {
  const onward = useOnward();
  return (
    <><Facts all={[
      [p("did.woken"), p(`did.woken.${pass.occasion ?? "unknown"}`)],
      [p("did.took"), took(pass.seconds)],
      [p("did.models"), pass.models.map((m) => (
        <span className="cp-model" key={m.name}>{m.name} <span className="soft">{parts([pn("did.calls", m.calls), m.input_tokens === null || m.output_tokens === null ? p("did.untold") : p("did.tokens", { input: few(m.input_tokens), output: few(m.output_tokens) })])}</span></span>
      ))],
      [p("did.tools"), pass.tools.length ? listed(pass.tools) : p("did.noTools")],
      [p("did.messages"), pass.sent && p(`did.sent.${pass.sent}`)],
    ]} /><p className="cp-all"><Link to={addressOfDeed({ what: "pass", id: pass.id }) as never} {...onward} className="cp-go">{p("deed.open")}<ArrowRight className="i" aria-hidden="true" /></Link></p></>
  );
}
