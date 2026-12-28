import { useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, AudioLines, BrainCircuit, ChevronDown, CircleQuestionMark, FileText, Monitor, Music, Plug, Send, Share2, Users, Vote, Wrench, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import type { Place } from "../api/managed";
import { panel, toPass, type Changed, type Pass, type PassItem, type PassWhole, type Use, type Whose } from "../api/panel";
import { parts, t } from "../i18n";
import { size as bytes } from "../documents/files";
import { platformName } from "../shell/people";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { calendarDay, clock, dayHeading, hourMinute, onDay } from "../time";
import { addressOfEntry, together } from "./AuditLog";
import { addressOfWay } from "./Connections";
import type { PageName } from "./names";
import { onIt, whoseChanges } from "./pages";
import { Cost, counted, Facts, few, Head, Is, jobName, took } from "./parts";
import { addressOfPrice } from "./Price";
import { addressOfPlace } from "./registry";
import { addressOfSetting } from "./Setting";
import { ChangeLine, changedIn, headOf, isRates, lookedIn, moreOf, Result, useFromTo, useSetting, wasNew, wayOut, whoOf } from "./told";
import { spentOn } from "./used";
import { WayBack } from "./WayBack";
import { p, pn, type Word } from "./words";

/** The day and the minute, however long ago it is. */
const when = (at: string) => [dayHeading(onDay(calendarDay(Date.parse(at)))), hourMinute(Date.parse(at))];
const Back = () => <WayBack to="audit-log" />;

/** One thing of the log, with all that may be told of it. */
export function EntryPage({ item, places, pages }: { item: string; places: Place[]; pages: PageName[] }) {
  const what = item.startsWith("change-") ? "change" : item.startsWith("pass-") ? "pass" : null, id = item.slice(item.indexOf("-") + 1);
  return <><Back />{what === "pass" && onIt(places, "manage_settings") ? <OnePass key={id} id={id} pages={pages} /> : what === "change" ? <OneChange key={id} id={id} places={places} pages={pages} /> : <><Head title={p("page.audit-log")} /><p className="soft">{p("deed.unknown")}</p></>}</>;
}

type Alone = { data?: unknown; error: unknown };
/** One as the list has it that led here, until all of it is read. */
const useKept = <T extends { id: string }>(list: ["passes"] | ["changed", Whose | null], id: string) => useQueryClient().getQueriesData<InfiniteData<{ payload: { items: T[] } | null }>>({ queryKey: ["managed", "panel", ...list] }).flatMap(([, all]) => all?.pages ?? []).flatMap((page) => page.payload?.items ?? []).find((x) => x.id === id);
/** While it is read, and where it can't be. */
const Lacks = ({ read, what }: { read: Alone; what: string }) => (
  <><Head title={p("page.audit-log")} />{read.error ? <ReadNotice error={read.error} what={what} /> : read.data ? <p className="soft">{p("deed.unknown")}</p> : <Waiting what={what} many={5} />}</>
);

/** What somebody can do about it, where that is known. */
const Way = ({ to }: { to: ReturnType<typeof wayOut> }) => to && <p><Link to={to.to as never} className="cp-go">{to.says}<ArrowRight className="i" aria-hidden="true" /></Link></p>;
const orNothing = (n: number) => (n ? counted(n) : p("log.nothing"));
const Unknown = () => <span className="soft">{p("log.notKnown")}</span>;

/** One pass: what happened and what came of it in a sentence, then what it looked at and what it left, and folded how it went and what it took. */
function OnePass({ id, pages }: { id: string; pages: PageName[] }) {
  const read = useQuery(panel.pass(id)), kept = useKept<Pass>(["passes"], id), before = useBefore(id), whole = read.data?.payload ?? null, of: PassItem | undefined = whole ?? kept?.of;
  if (!of) return <Lacks read={read} what={p("read.deeds")} />;
  const row = toPass(of), more = moreOf(row), waited = whole?.calls.findLast((c) => c.outcome === "timeout")?.seconds ?? null;
  return (
    <>
      <Head title={headOf(row)} lede={parts([...when(of.began_at), row.group.name ?? t("room.unnamed"), whoOf(row)])}><Result row={row} waited={waited} /></Head>
      {more && <p className="log-more">{more}</p>}
      <Way to={wayOut(row, pages)} />
      <div className="log-parts">
        <section><h2>{p("log.looks")}</h2><Facts all={[
          [p("log.wasNew"), wasNew(of) ?? <Unknown />],
          [p("log.lookedUp"), of.looked_at.length ? of.looked_at.map(({ kind, count }) => <span className="cp-model" key={kind}>{pn("log.times", count, { what: lookedIn(kind), count: counted(count) })}</span>) : p("log.nothing")],
        ]} /></section>
        <section><h2>{p("log.came")}</h2><Facts all={[
          [p("log.took.claims"), orNothing(of.kept.claims)],
          [p("log.took.intentions"), orNothing(of.kept.intentions)],
          ...(whole ? [[p("log.sentTo"), whole.sendings.length ? whole.sendings.map((s, i) => <span className="cp-model" key={i}>{s.platform ? p("deed.wroteOn", { platform: platformName(s.platform) }) : p("deed.wroteElsewhere")} <Is mood={s.verdict === "arrived" ? "ok" : s.verdict === "uncertain" ? "soft" : "bad"}>{p(`did.sent.${s.verdict}`)}</Is></span>) : p("log.nothing")] as [string, ReactNode]] : []),
          [p("log.didIt"), whole && whole.acts.length > 0 && whole.acts.map((a, i) => { const Mark = DID_BY[a.act]; return <span className="cp-model" key={i}><Mark className="i" aria-hidden="true" /> {p(`deed.act.${a.act}`)} <Ending state={a.state} /></span>; })],
          [p("log.after"), of.outcome === "failed" && (of.taken_up_again ? <Link to={addressOfEntry({ what: "pass", id: of.taken_up_again.id }) as never} className="cp-go">{parts(when(of.taken_up_again.began_at))}<ArrowRight className="i" aria-hidden="true" /></Link> : p("log.after.none"))],
        ]} /></section>
      </div>
      {before.length > 0 && <section><h2>{p("log.sameBefore")}</h2><ul className="log-before">{before.map((x) => <li key={x.id}><Link to={addressOfEntry({ what: "pass", id: x.id }) as never}>{parts(when(x.at))}</Link></li>)}</ul></section>}
      {whole ? <><Fold title={p("log.steps")} says={stepsIn(whole)}><Steps of={whole} /></Fold><Fold title={p("log.itTook")} says={took(whole.seconds)}><Took of={whole} /></Fold></> : read.isPending ? <Waiting what={p("read.order")} many={2} /> : <ReadNotice error={read.error} what={p("read.order")} />}
      <p className="small soft">{p("log.never")}</p>
    </>
  );
}
/** Those that failed the same way right before it, as far as the list that led here has them: there they are one row. */
function useBefore(id: string): Pass[] {
  const lists = useQueryClient().getQueriesData<InfiniteData<{ payload: { items: Pass[] } | null }>>({ queryKey: ["managed", "panel", "passes"] });
  for (const [, all] of lists) {
    const items = all?.pages.flatMap((page) => page.payload?.items ?? []) ?? [], at = items.findIndex((x) => x.id === id), times = at < 0 ? 0 : (together(items.slice(at))[0]?.times ?? 0);
    if (times > 1) return items.slice(at + 1, at + times);
  }
  return [];
}

/** What of a page only some want to see, behind its name. */
const Fold = ({ title, says, children }: { title: string; says: ReactNode; children: ReactNode }) => (
  <Collapsible className="log-fold">
    <h2><CollapsibleTrigger>{title}<span className="soft">{says}</span><ChevronDown className="i turn" aria-hidden="true" /></CollapsibleTrigger></h2>
    <CollapsibleContent>{children}</CollapsibleContent>
  </Collapsible>
);
const DID_BY: Record<PassWhole["acts"][number]["act"], LucideIcon> = { document: FileText, social: Share2, vote: Vote, music: Music, voice: AudioLines, computer: Monitor, helper: Users, outside_tool: Plug };
const Ending = ({ state, error }: { state: Use["state"]; error?: Use["error"] }) => state && <Is mood={state === "done" ? "ok" : state === "failed" ? "bad" : "soft"} {...(state === "uncertain" && { mark: CircleQuestionMark })}>{p(error && error !== "error" ? `log.use.${error}` : `log.use.${state}`)}</Is>;
function by<T>(all: T[], key: (of: T) => string) { const groups = new Map<string, T[]>(); for (const of of all) { const is = key(of); groups.set(is, [...(groups.get(is) ?? []), of]); } return groups; }
/** Like steps, however far apart they were: the calls of one job, and the uses of tools that did the same sort of thing. */
type Same = { at: string; mark: LucideIcon; says: string; seconds: number | null; uses: Use[]; failed: string | null };
function sameSteps({ calls, uses }: PassWhole): Same[] {
  const jobs = by(calls, (c) => c.job), sorts = by(uses, (u) => `${u.does} ${u.kind}`);
  return [
    ...[...jobs].map(([job, of]): Same => { const bad = of.findLast((c) => c.outcome !== "ok"); return { at: of[0]!.at, mark: BrainCircuit, says: parts([pn("log.thought", of.length, { count: counted(of.length) }), jobs.size > 1 && jobName(job)]), seconds: of.reduce((n, c) => n + c.seconds, 0), uses: [], failed: bad ? p(`deed.call.${bad.outcome as "failed" | "timeout"}`) : null }; }),
    ...[...sorts.values()].map((of): Same => {
      const { does, kind } = of[0]!, what = does === "looks" ? p("log.lookedStep", { where: lookedIn(kind ?? "other") }) : does === "changes" ? changedIn(kind ?? "other") : p("log.otherTool");
      return { at: of[0]!.at, mark: does === "changes" && kind === "chat" ? Send : Wrench, says: of.length > 1 ? pn("log.times", of.length, { what, count: counted(of.length) }) : what, seconds: of.every((u) => u.seconds !== null) ? of.reduce((n, u) => n + u.seconds!, 0) : null, uses: of, failed: null };
    }),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}
const stepsIn = (of: PassWhole) => sameSteps(of).slice(0, 2).map((s) => s.says).join(" · ");
/** How long after the beginning. A minute of the clock would be the same for all of them. */
const sinceBegin = (at: string, began: string) => { const after = (Date.parse(at) - Date.parse(began)) / 1_000; return after < 0.1 ? p("log.first") : p("log.afterThat", { time: took(after) }); };
const sizeOf = ({ result_size: size }: Use) => size && (size.unit === "bytes" ? bytes(size.amount) : pn("log.size.things", size.amount, { count: counted(size.amount) }));
/** How it went: what it did of each sort, in the order in which it began that, and below it each single use with how it ended, how long it took and how much came of it. */
function Steps({ of }: { of: PassWhole }) {
  const all = sameSteps(of);
  if (!all.length) return <p className="soft">{p("deed.nothing")}</p>;
  return (
    <ol className="log-steps">{all.map(({ mark: Mark, says, seconds, uses, failed }, i) => (
      <li key={i}>
        <Mark className="i" aria-hidden="true" /><span>{says}</span><span className="small soft">{seconds !== null && took(seconds)}</span>{failed && <Is mood="bad">{failed}</Is>}
        {uses.length > 0 && <ul>{uses.map((u, k) => <li key={k}><code>{u.tool}</code><span className="small soft">{parts([sinceBegin(u.at, of.began_at), uses.length > 1 && u.seconds !== null && took(u.seconds), sizeOf(u)])}</span><Ending state={u.state} error={u.error} /></li>)}</ul>}
      </li>
    ))}</ol>
  );
}
function Took({ of }: { of: PassWhole }) {
  const spent = spentOn(of);
  return <Facts all={[
    [p("did.models"), of.models.map((m) => <span className="cp-model" key={m.name}>{m.name}{m.served_model && m.served_model !== m.name && <span className="soft"> {p("deed.served", { model: m.served_model })}</span>} <span className="soft">{parts([pn("did.calls", m.calls), m.input_tokens === null || m.output_tokens === null ? p("did.untold") : p("did.tokens", { input: few(m.input_tokens), output: few(m.output_tokens) })])}</span></span>)],
    [p(spent.listed ? "use.costListed" : "use.cost"), <Cost of={spent} />],
  ]} />;
}

/** The part of a room or a group that was changed, as its page calls it. */
const FIELD: Partial<Record<string, Word>> = { name: "rooms.set.name", purpose: "rooms.set.purpose", ambient: "rooms.set.ambient", location_disclosure: "rooms.set.where", home_room: "rooms.set.unasked", proactive: "rooms.set.unasked", voice: "rooms.set.voice", tools: "rooms.set.tools", takes_new_channels: "rooms.set.takes" };
/** Where what was changed stands today, for whoever may open that page. */
function placeOf({ change, subject }: Changed, one: ReturnType<typeof useSetting>, places: Place[], pages: PageName[]): string | null {
  const may = (page: PageName, to: string) => (pages.includes(page) ? to : null);
  if (change === "setting") return one ? may("behaviour", addressOfSetting(one)) : null;
  if (change === "feature") return may("behaviour", "/panel/behaviour");
  if (change === "price") return may("usage", addressOfPrice(subject));
  if (change === "version") return may("instance", "/panel/instance");
  if (change === "manager_given" || change === "manager_taken") return may("people", `/panel/people/${encodeURIComponent(subject)}`);
  if (change.startsWith("room_") || change.startsWith("group_")) return places.some((x) => x.id === subject) ? addressOfPlace(subject) : null;
  return may("connections", addressOfWay(subject));
}

function OneChange({ id, places, pages }: { id: string; places: Place[]; pages: PageName[] }) {
  const whose = whoseChanges(places), read = useQuery(panel.change(whose, id)), kept = useKept<Changed>(["changed", whose], id), of = read.data?.payload ?? kept;
  if (!of) return <Lacks read={read} what={p("read.changed")} />;
  return <OfChange of={of} places={places} pages={pages} known={read.error} />;
}
function OfChange({ of, places, pages, known }: { of: Changed; places: Place[]; pages: PageName[]; known: unknown }) {
  // Of a setting its name already says from what to what.
  const moved = useFromTo(of.change === "price" ? of : null), way = wayOut(of, pages), one = useSetting(of.change === "setting" ? of.subject : null), to = placeOf(of, one, places, pages);
  return (
    <>
      <Head title={<ChangeLine of={of} />} lede={parts([...when(of.at), of.group && (of.group.name ?? t("room.unnamed")), whoOf(of)])}><Result row={of} /></Head>
      <ReadNotice error={known} what={p("read.changed")} />
      <Way to={way} />
      <Facts all={[
        [p("deed.moved"), moved],
        [p("deed.counts"), of.change === "price" && isRates(of.after) && (of.after.since ? p("price.since", { when: clock(of.after.since) }) : p("price.always"))],
        [p("deed.field"), of.field && (FIELD[of.field] ? p(FIELD[of.field]!) : of.field)],
      ]} />
      {to && !way && <p><Link to={to as never} className="cp-go">{p("deed.now")}<ArrowRight className="i" aria-hidden="true" /></Link></p>}
    </>
  );
}
