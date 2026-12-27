import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { BookOpenText, ChevronDown, CircleQuestionMark, LoaderCircle, FileText, Image, MessageCircle, Moon, PenLine, Sparkles, SlidersHorizontal, UserPlus, Heart, type LucideIcon } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { Button } from "@portal/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import type { Place } from "../api/managed";
import { panel, type Act, type Changed, type Deed, type Narrowed, type Pass, type PassItem } from "../api/panel";
import { listed, t } from "../i18n";
import { nowMs } from "../now";
import { nameOf } from "../shell/people";
import { Nothing, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { calendarDay, dateOfDay, dayHeading, hourMinute, onDay } from "../time";
import { declared, valued } from "./Setting";
import { nameOfWay } from "./Connections";
import { Choice, Facts, few, Head, Is, tokensOf, took } from "./parts";
import { p, pn } from "./words";

const KINDS = ["answer", "reflection", "own", "act", "change"] as const, OUTCOMES = ["done", "silent", "failed"] as const;
/** For how many days back there is one to choose. */
const BACK = 14;
type Choosing = { group: string; kind: "all" | (typeof KINDS)[number]; outcome: "all" | (typeof OUTCOMES)[number]; day: string; by: string };
const ALL: Choosing = { group: "all", kind: "all", outcome: "all", day: "all", by: "all" };

/** Everything she did and everything that was changed, as one list, newest first. */
export function ActivityPage({ places }: { places: Place[] }) {
  const [chosen, setChosen] = useState(ALL), { group, kind, outcome, day, by } = chosen;
  const choose = (part: Partial<Choosing>) => setChosen({ ...chosen, ...part });
  const some = { ...(group !== "all" && { group }), ...(outcome !== "all" && { outcome }), ...(day !== "all" && { day }) } satisfies Narrowed;
  // Who changed something is asked of changes alone, and of her own doings there is nobody to name.
  const does = kind !== "change" && by === "all", changes = kind === "all" || kind === "change";
  const of = { ...some, ...(kind !== "all" && kind !== "change" && { kind }) }, acting = does && (kind === "all" || kind === "act"), passing = does && kind !== "act";
  const passes = useInfiniteQuery({ ...panel.passes(of), enabled: passing }), acts = useInfiniteQuery({ ...panel.acts(of), enabled: acting }), changed = useInfiniteQuery({ ...panel.changed({ ...some, ...(by !== "all" && { by }) }), enabled: changes });
  const reads = [...(passing ? [passes] : []), ...(acting ? [acts] : []), ...(changes ? [changed] : [])];
  // The lists are read apart. Below the last of one that goes on something of it may still be missing, so nothing older is shown before that is read.
  const ends = Math.max(0, ...reads.filter((r) => r.hasNextPage).map((r) => { const last = r.data!.pages.flatMap((page): (Deed | Changed)[] => page.payload?.items ?? []).at(-1); return last ? Date.parse(last.at) : Infinity; }));
  // A page may be empty and the list go on all the same. Then the next one is read without being asked for, for there is nothing to look at yet.
  const on = reads.find((r) => r.hasNextPage && !r.isFetching && !r.isError && !r.data!.pages.at(-1)!.payload?.items.length)?.fetchNextPage;
  useEffect(() => void on?.());
  const rows = reads.flatMap((r): (Deed | Changed)[] => (r.data?.pages ?? []).flatMap((page): (Deed | Changed)[] => page.payload?.items ?? [])).filter((r) => Date.parse(r.at) >= ends).sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  const waits = reads.some((r) => r.isPending) || !!on || ends === Infinity, today = calendarDay(nowMs()), whom = useWhom();
  const all = (word: string, items: { value: string; label: string }[]) => [{ value: "all", label: word }, ...items];
  return (
    <>
      <Head title={p("page.activity")} lede={p("lede.activity")} />
      <div className="cp-filters">
        <Choice label={p("did.kind")} value={kind} onChoose={(to) => choose({ kind: to as Choosing["kind"], ...(to !== "all" && to !== "change" && { by: "all" }) })} items={all(p("did.kind.all"), KINDS.map((k) => ({ value: k, label: p(`did.kind.${k}`) })))} />
        <Choice label={p("did.group")} value={group} onChoose={(to) => choose({ group: to })} items={all(p("did.group.all"), places.filter((x) => x.kind === "unit").map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") })))} />
        <Choice label={p("did.outcome")} value={outcome} onChoose={(to) => choose({ outcome: to as Choosing["outcome"] })} items={all(p("did.outcome.all"), OUTCOMES.map((o) => ({ value: o, label: p(`did.outcome.${o}`) })))} />
        <Choice label={p("did.day")} value={day} onChoose={(to) => choose({ day: to })} items={all(p("did.day.all"), Array.from({ length: BACK }, (_, i) => ({ value: dateOfDay(today - i), label: dayHeading(onDay(today - i)) })))} />
        <Choice label={p("did.by")} value={by} onChoose={(to) => choose({ by: to, ...(to !== "all" && { kind: "change" }) })} items={all(p("did.by.all"), whom)} />
      </div>
      {passing && <ReadNotice error={passes.error} what={p("read.deeds")} shownAt={passes.data && passes.dataUpdatedAt} />}
      {acting && <ReadNotice error={acts.error} what={p("read.acts")} shownAt={acts.data && acts.dataUpdatedAt} />}
      {changes && <ReadNotice error={changed.error} what={p("read.changed")} shownAt={changed.data && changed.dataUpdatedAt} />}
      {waits && !rows.length ? <Waiting what={p("read.deeds")} many={6} /> : !rows.length && reads.every((r) => r.data) && <Nothing>{p("did.none")}</Nothing>}
      <div className="cp-did" aria-busy={reads.some((r) => r.isPlaceholderData)}>
        {rows.map((row, i) => {
          const on = calendarDay(Date.parse(row.at)), fresh = i === 0 || calendarDay(Date.parse(rows[i - 1]!.at)) !== on;
          return <Fragment key={`${row.what} ${row.id}`}>{fresh && <h2>{dayHeading(onDay(on))}</h2>}<Row row={row} /></Fragment>;
        })}
      </div>
      {reads.some((r) => r.hasNextPage) && <Button variant="ghost" disabled={reads.some((r) => r.isFetchingNextPage)} onClick={() => reads.forEach((r) => void (r.hasNextPage && r.fetchNextPage()))}>{p("did.earlier")}</Button>}
    </>
  );
}

/** Whoever changed something, as far as the newest changes name them. */
function useWhom() {
  const { data } = useInfiniteQuery(panel.changed({})), who = new Map((data?.pages ?? []).flatMap((page) => page.payload?.items ?? []).flatMap(({ by }) => (by ? [[by.id, by.name] as const] : [])));
  return [...who].map(([value, label]) => ({ value, label }));
}

const MARKS: Record<NonNullable<Pass["kind"]> | Act["act"], LucideIcon> = { answer: MessageCircle, reflection: Moon, own: Sparkles, document_made: FileText, document_revised: PenLine, picture_made: Image, followed: UserPlus, liked: Heart };
/** What it was, in a few words. */
function called(row: Deed) {
  if (row.what === "act") return p(`did.${row.act}`);
  if (row.kind === null) return p("did.unnamed");
  if (row.outcome === "failed") return p(`did.${row.kind}.failed`);
  return p(row.kind === "answer" && row.outcome === "silent" ? "did.answer.silent" : `did.${row.kind}`);
}
export const whoOf = ({ by, process }: Changed) => (by ? nameOf(by) : p(process ? `did.process.${process}` : "did.somebody"));

/** A change by what was changed, called as its own page calls it. */
export function ChangeLine({ of: { change, subject, group, name: said }, called: name = "Nora" }: { of: Changed; called?: string }) {
  const settings = useQuery({ ...panel.settings, enabled: change === "setting" }), one = settings.data?.payload?.items.find((s) => s.id === subject);
  if (change === "version") return <>{p("change.version")}</>;
  const way = change === "connected" || change === "disconnected" || change.startsWith("credential");
  const what = change === "setting" ? (one ? declared(one).name : subject) : change === "feature" && subject === "gallery" ? t("manage.nora.feature.gallery") : way ? nameOfWay({ id: subject, kind: "chat" }) : (said ?? subject);
  return <>{p(`change.${change}`, { what: what || name, where: group?.name ?? name })}</>;
}
/** From what to what, in the words of what was changed. */
function useFromTo({ change, subject, from, to }: Changed) {
  const settings = useQuery({ ...panel.settings, enabled: change === "setting" }), one = settings.data?.payload?.items.find((s) => s.id === subject);
  if (from === null || to === null) return null;
  const say = (v: string) => (change === "feature" ? p(v === "on" ? "set.on" : "set.off") : one ? valued(v, declared(one)) : v);
  return p("did.fromTo", { from: say(from), to: say(to) });
}

const Ended = ({ row }: { row: Deed | Changed }) => {
  if (row.outcome === "failed") return <Is mood="bad">{p("did.outcome.failed")}</Is>;
  if (row.outcome === "silent") return <Is mood="soft">{p("did.outcome.silent")}</Is>;
  if (row.outcome === "running") return <Is mood="soft" mark={LoaderCircle}>{p("did.outcome.running")}</Is>;
  if (row.outcome === "unknown") return <Is mood="soft" mark={CircleQuestionMark}>{p("did.outcome.unknown")}</Is>;
  if (row.what !== "pass" || !row.of.sent) return <Is mood="ok">{p("did.outcome.done")}</Is>;
  const { sent } = row.of;
  return <Is mood={sent === "arrived" ? "ok" : sent === "uncertain" ? "soft" : "bad"}>{p(`did.sent.${sent}`)}</Is>;
};

function Row({ row }: { row: Deed | Changed }) {
  const pass = row.what === "pass" ? row : null, Icon = row.what === "change" ? (row.change === "version" ? BookOpenText : SlidersHorizontal) : row.what === "act" ? MARKS[row.act] : row.kind ? MARKS[row.kind] : CircleQuestionMark;
  // What some calls did not tell is not in the number, so where nobody told anything there is none.
  const each = pass?.of.models.map(({ input_tokens: input, output_tokens: output }) => tokensOf({ input, output })) ?? [], tokens = each.every((n) => n === null) ? null : each.reduce<number>((a, b) => a + (b ?? 0), 0);
  const line = (
    <>
      <time dateTime={row.at}>{hourMinute(Date.parse(row.at))}</time>
      <Icon className="i" aria-hidden="true" />
      <span className="cp-what">{row.what === "change" ? <ChangeLine of={row} /> : called(row)}{row.what === "change" && <Moved of={row} />}</span>
      <span className="soft">{row.what === "change" ? whoOf(row) : (row.group.name ?? t("room.unnamed"))}</span>
      <span className="cp-num soft">{pass && took(pass.of.seconds)}</span>
      <span className="cp-num soft">{pass && (tokens === null ? p("did.untold") : p(each.includes(null) ? "did.tokensLeast" : "did.tokensOnly", { count: few(tokens) }))}</span>
      <Ended row={row} />
    </>
  );
  // Of the rest there is nothing more to tell, so there is nothing to open.
  if (!pass) return <div className="cp-row">{line}<span /></div>;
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

/** All that is told of one pass, and never what was said in it. */
function Whole({ pass }: { pass: PassItem }) {
  return (
    <Facts all={[
      [p("did.woken"), p(`did.woken.${pass.occasion ?? "unknown"}`)],
      [p("did.took"), took(pass.seconds)],
      [p("did.models"), pass.models.map((m) => (
        <span className="cp-model" key={m.name}>{m.name} <span className="soft">{pn("did.calls", m.calls)}, {m.input_tokens === null || m.output_tokens === null ? p("did.untold") : p("did.tokens", { input: few(m.input_tokens), output: few(m.output_tokens) })}</span></span>
      ))],
      [p("did.tools"), pass.tools.length ? listed(pass.tools) : p("did.noTools")],
      [p("did.messages"), pass.sent && p(`did.sent.${pass.sent}`)],
      [p("did.trace"), pass.trace_id],
    ]} />
  );
}
