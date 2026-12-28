import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Unserved } from "../api/client";
import { isHere, type Place } from "../api/managed";
import { LENGTHS, panel, type Changed, type Deed, type Narrowed, type Whose } from "../api/panel";
import { listed, t } from "../i18n";
import { nowMs } from "../now";
import { nameOf } from "../shell/people";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { calendarDay, dateOfDay, dayHeading, hourMinute, onDay, writtenDay } from "../time";
import { DataTable, PAGE, usePage, type Column } from "./DataTable";
import type { PageName } from "./names";
import { NotYet } from "./NotYet";
import { whoseChanges } from "./pages";
import { Choice, counted, Head, took } from "./parts";
import { ChangeLine, Ended, headOf, MarkOf, moreOf, Result, useFromTo, wayOut, whoOf, whyOf } from "./told";
import { useView } from "./view";
import { p, pn, type Word } from "./words";

const KINDS = ["answer", "reflection", "own", "act", "change"] as const, OUTCOMES = ["failed", "done", "silent"] as const;
/** For how many days back there is one to choose. */
const BACK = 14;
/** What stands for no choice in a list. */
const ALL = "all";
/** Who did what no person did: she herself. No person has such an id. */
const HER = "nora";
type Filter = "kind" | "group" | "outcome" | "day" | "by";
/** What an address asks for, where that is one of those there are. */
const one = <T extends string>(of: readonly T[], asked: string | undefined) => of.find((x) => x === asked);

/** One row: what happened, and where the same went wrong the same way before it without anything between, how often and since when. */
export type Row = { row: Deed | Changed; times: number; since: string };
/** What two failures have to share to be the same one again. One that was broken off tells what became of it, so each of those stands by itself. */
const failure = (row: Deed | Changed) => (row.outcome !== "failed" || row.what === "act" || (row.what === "pass" && row.of.reason === "restarted") ? null : JSON.stringify(row.what === "pass" ? [row.kind, row.group.id, row.of.reason] : [row.change, row.subject, row.reason]));
export function together(rows: (Deed | Changed)[]): Row[] {
  return rows.reduce<Row[]>((all, row) => {
    const last = all.at(-1), is = failure(row);
    if (last && is !== null && is === failure(last.row)) { last.times++; last.since = row.at; } else all.push({ row, times: 1, since: row.at });
    return all;
  }, []);
}

/** Everything that happened, as one list, newest first: what she did and what was changed. By what it is narrowed stands in its address. Whoever may manage her connections alone is told of those, and by nothing that there is more. */
export function AuditLog({ places, pages }: { places: Place[]; pages: PageName[] }) {
  const whose = whoseChanges(places), hers = whose !== "connections", ends = OUTCOMES.filter((o) => hers || o !== "silent");
  const [view, show] = useView(), kind = hers ? one(KINDS, view.kind) : undefined, group = hers ? view.group : undefined, outcome = one(ends, view.outcome), { day } = view, by = hers || view.by !== HER ? view.by : undefined, chosen = [kind, group, outcome, day, by].filter(Boolean).length;
  const some = { ...(group && { unit: group }), ...(outcome && { outcome }), ...(day && { date: day }) } satisfies Narrowed;
  // Who changed something is asked of changes alone, and all that isn't one she did herself.
  const does = hers && kind !== "change" && (!by || by === HER), changes = (!kind || kind === "change") && by !== HER;
  const of = { ...some, ...(kind && kind !== "change" && { kind }) }, acting = does && (!kind || kind === "act"), passing = does && kind !== "act";
  const passes = useInfiniteQuery({ ...panel.passes(of), enabled: passing }), acts = useInfiniteQuery({ ...panel.acts(of), enabled: acting }), changed = useInfiniteQuery({ ...panel.changed(whose, { ...some, ...(by && { by }) }), enabled: changes });
  const reads = [...(passing ? [passes] : []), ...(acting ? [acts] : []), ...(changes ? [changed] : [])].map((read) => ({ read, items: (read.data?.pages ?? []).flatMap((page): (Deed | Changed)[] => page.payload?.items ?? []) }));
  // The lists are read apart. Below the last of one that goes on something of it may still be missing, so nothing older is shown before that is read.
  const until = reads.map(({ read, items }) => (read.hasNextPage ? (items.length ? Date.parse(items.at(-1)!.at) : Infinity) : 0)), upTo = Math.max(0, ...until), goesOn = upTo > 0;
  const rows = reads.flatMap(({ items }) => items).filter((r) => Date.parse(r.at) >= upTo).sort((a, b) => Date.parse(b.at) - Date.parse(a.at)), all = together(rows), [asked, onPage] = usePage(), page = goesOn ? asked : Math.min(asked, Math.max(1, Math.ceil(all.length / PAGE)));
  // One more than is shown, for only then is it known that the last of them goes on no further, and that there is another page.
  const short = goesOn && all.length <= page * PAGE, on = short ? reads.filter(({ read }, i) => until[i]! >= upTo && !read.isFetching && !read.isError).map(({ read }) => read.fetchNextPage) : [];
  useEffect(() => { for (const next of on) void next(); });
  const failed = reads.some(({ read }) => read.isError), waits = reads.some(({ read }) => read.isPending) || (short && !failed), inSight = all.slice((page - 1) * PAGE, page * PAGE), today = calendarDay(nowMs()), [whom, readOn] = useWhom(whose), now = useToday(whose, hers);
  // What no route serves has been answered with that, and is nothing to narrow the list to.
  const answered = reads.every(({ read }) => read.data || read.error instanceof Unserved), noActs = useInfiniteQuery({ ...panel.acts({}), enabled: hers }).error instanceof Unserved, kinds = KINDS.filter((k) => k !== "act" || !noActs || kind === "act");
  const filter = (of: Filter, name: Word, value: string | undefined, word: Word, items: { value: string; label: string }[], onOpen?: () => void) => <Choice named {...(onOpen && { onOpen })} label={p(name)} value={value ?? ALL} onChoose={(to) => show({ [of]: to === ALL ? undefined : to })} items={[{ value: ALL, label: p(word) }, ...items]} />;
  const persons = [...(hers ? [{ value: HER, label: "Nora" }] : []), ...whom], days = Array.from({ length: BACK }, (_, i) => dateOfDay(today - i));
  const controls = <>
    {filter("outcome", "did.outcome", outcome, "did.outcome.all", ends.map((o) => ({ value: o, label: p(`did.outcome.${o}`) })))}
    {hers && filter("kind", "did.kind", kind, "did.kind.all", kinds.map((k) => ({ value: k, label: p(`did.kind.${k}`) })))}
    {hers && filter("group", "did.group", group, "did.group.all", places.filter((x) => x.kind === "unit" && isHere(x)).map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") })))}
    {filter("by", "log.who", by, "log.who.all", by && !persons.some((w) => w.value === by) ? [...persons, { value: by, label: t("graph.somebody") }] : persons, readOn)}
    {filter("day", "did.day", day, "did.day.all", [...days.map((date, i) => ({ value: date, label: dayHeading(onDay(today - i)) })), ...(day && !days.includes(day) ? [{ value: day, label: writtenDay(day) }] : [])])}
  </>;
  const columns = useMemo((): Column<Row>[] => [
    { id: "when", name: p("did.when"), cell: ({ row }) => <time dateTime={row.at}>{hourMinute(Date.parse(row.at))}</time> },
    { id: "what", name: p("did.what"), names: true, cell: ({ row }) => <What row={row} /> },
    { id: "result", name: p("did.outcome"), cell: ({ row }) => <Result row={row} /> },
    { id: "you", name: p("log.you"), rare: true, cell: ({ row }) => { const way = wayOut(row, pages); return way && <Link to={way.to as never} className="cp-go">{way.says}<ArrowRight className="i" aria-hidden="true" /></Link>; } },
    ...(hers ? [{ id: "where", name: p("log.where"), wide: true, cell: ({ row }: Row) => row.group && (row.group.name ?? t("room.unnamed")) }] : []),
    { id: "who", name: p("log.who"), wide: hers, cell: ({ row }) => whoOf(row) },
    ...(hers ? [{ id: "took", name: p("did.took"), number: true, wide: true, cell: ({ row }: Row) => row.what === "pass" && row.outcome !== "running" && took(row.of.seconds) }] : []),
  ], [hers, pages.join(), p("did.when")]);
  const count = chosen ? (goesOn ? p("log.least", { count: counted(rows.length) }) : pn("table.found", rows.length)) : now;
  return (
    <>
      <Head title={p("page.audit-log")} lede={p(hers ? "lede.audit-log" : "lede.changes")} />
      {passing && <ReadNotice error={passes.error} what={p("read.deeds")} shownAt={passes.data && passes.dataUpdatedAt} />}
      {acting && <ReadNotice error={acts.error} what={p("read.acts")} shownAt={acts.data && acts.dataUpdatedAt} />}
      {changes && <ReadNotice error={changed.error} what={p("read.changed")} shownAt={changed.data && changed.dataUpdatedAt} />}
      <DataTable<Row> label={p("page.audit-log")} columns={columns} part={{ rows: inSight, page, onPage, more: all.length > page * PAGE || (goesOn && !failed) }}
        id={({ row }) => `${row.what} ${row.id}`} to={({ row }) => (row.what === "act" ? undefined : addressOfEntry(row))} mark={({ row }) => <MarkOf row={row} />} says={(of) => <More of={of} />}
        short={(of) => ({ says: <Short {...of} />, value: (of.row.outcome !== "done" || (of.row.what === "pass" && !!of.row.of.sent && of.row.of.sent !== "arrived")) && <Ended row={of.row} /> })}
        group={({ row }) => { const day = calendarDay(Date.parse(row.at)); return { id: day, name: dayHeading(onDay(day)) }; }}
        filters={{ controls, chosen, onClear: () => show({ kind: undefined, group: undefined, outcome: undefined, day: undefined, by: undefined }) }} count={count || undefined}
        busy={reads.some(({ read }) => read.isPlaceholderData) || (waits && inSight.length > 0)} empty={waits ? <Waiting what={p(hers ? "read.deeds" : "read.changed")} many={6} /> : answered && <NotYet>{p(hers ? "did.nothing" : "did.noChange")}</NotYet>} />
    </>
  );
}

/** What happened, as the link to all that is told of it. */
const What = ({ row }: { row: Deed | Changed }) => (row.what === "change" ? <ChangeLine of={row} /> : <>{headOf(row)}</>);
/** The same so many times before it, or else what came of it. */
function useMore({ row, times, since }: Row): string | null {
  const moved = useFromTo(row.what === "change" && row.change === "price" ? row : null);
  if (times > 1) return pn("log.again", times, { day: writtenDay(dateOfDay(calendarDay(Date.parse(since)))) });
  return row.what === "change" ? moved : moreOf(row);
}
const More = ({ of }: { of: Row }) => <>{useMore(of)}</>;
/** The line below the name on a phone: when, where or who, and what came of it or why nothing did. */
function Short(of: Row) {
  const { row } = of, more = useMore(of), why = whyOf(row), where = row.what === "change" ? whoOf(row) : (row.group.name ?? t("room.unnamed"));
  return <><time dateTime={row.at}>{hourMinute(Date.parse(row.at))}</time>{t("join.parts")}{[where, why, (!why || of.times > 1) && more].filter(Boolean).join(" · ")}</>;
}

/** What today came to, in one line. What nobody counts there is left out, and nothing is said while it isn't known. */
function useToday(whose: Whose | null, hers: boolean): string | null {
  const counts = useQuery({ ...panel.counts(LENGTHS[0]), enabled: hers }), made = useInfiniteQuery(panel.changed(whose, {})), today = dateOfDay(calendarDay(nowMs()));
  if (!made.data || (hers && !counts.data)) return null;
  const of = counts.data?.payload?.days.find((d) => d.date === today), changes = made.data.pages.flatMap((page) => page.payload?.items ?? []), those = changes.filter((c) => dateOfDay(calendarDay(Date.parse(c.at))) === today);
  const said = [...(["answered", "reflected", "own", "silent"] as const).flatMap((did) => (of?.[did] ? [pn(`log.today.${did}`, of[did], { count: counted(of[did]) })] : [])), ...(those.length ? [pn("log.today.changes", those.length, { count: counted(those.length) })] : [])];
  const failed = (of?.failed ?? 0) + those.filter((c) => c.outcome === "failed").length;
  if (!said.length && !failed) return p("log.today.none");
  const all = said.length ? p("log.today", { all: listed(said) }) : "";
  return failed ? p("log.today.failed", { all, count: counted(failed) }).trim() : all;
}

/** Whoever changed something. The newest changes name them, and the rest is read once somebody wants to choose. */
function useWhom(whose: Whose | null): [{ value: string; label: string }[], () => void] {
  const { data, hasNextPage, isFetching, isError, fetchNextPage } = useInfiniteQuery(panel.changed(whose, {})), [all, setAll] = useState(false);
  useEffect(() => { if (all && hasNextPage && !isFetching && !isError) void fetchNextPage(); });
  const who = new Map((data?.pages ?? []).flatMap((page) => page.payload?.items ?? []).flatMap(({ by }) => (by ? [[by.id, nameOf(by)] as const] : [])));
  return [[...who].map(([value, label]) => ({ value, label })), () => setAll(true)];
}

/** Where one of them stands by itself. Passes and changes are counted apart, so its address says which of the two it is. */
export const addressOfEntry = ({ what, id }: { what: "pass" | "change"; id: string }) => `/panel/audit-log/${what}-${encodeURIComponent(id)}`;
