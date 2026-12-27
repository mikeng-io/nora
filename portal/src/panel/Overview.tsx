import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, CircleQuestionMark, Timer, TriangleAlert, X } from "lucide-react";
import { useState, type ReactNode } from "react";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@portal/ui/hover-card";
import { Progress } from "@portal/ui/progress";
import { Separator } from "@portal/ui/separator";
import type { Place } from "../api/managed";
import { DID, LENGTHS, panel, type Counts, type Length, type PassCounts } from "../api/panel";
import { q } from "../api/queries";
import { listed, t } from "../i18n";
import { nowMs, useNow } from "../now";
import { OneOf } from "../shell/OneOf";
import { atPresent, grouped, type PartState } from "../status/vitals";
import { nameOf, saying } from "../status/words";
import { ReadNotice } from "../threads/ReadNotice";
import { age, calendarDay, clock, dayOfDate, onDay, writer } from "../time";
import { ChangeLine, whoOf } from "./Activity";
import type { Row, Series } from "./charts";
import { useConnections } from "./connected";
import { MarkOf, nameOfWay } from "./Connections";
import { Bars, Box, Figure, Ring, Shares, Shown, type Change } from "./dash";
import type { PageName } from "./names";
import { addressOf, calledOf, type usePages, type useSetup } from "./pages";
import { counted, Facts, few, Head, Is, jobName, money, needs, Stands, tokensOf, took, well, type Mood } from "./parts";
import { DaysTaken, named } from "./DaysTaken";
import { monthOf, spent, together, useDays, type Used } from "./used";
import { p, pn } from "./words";

type Told = ReturnType<typeof useSetup>;
type Steps = ReturnType<typeof usePages>["steps"];
/** Whether anything needs the one who looks, how busy she was and what it took, and the newest of each page that is theirs. */
export function Overview({ places, told, pages, steps }: { places: Place[]; told: Told; pages: PageName[]; steps: Steps }) {
  const { setup } = told, [length, setLength] = useState<Length>(14);
  const has = (page: PageName) => pages.includes(page), there = places.filter((x) => !x.retired), groups = pn("overview.groups", there.filter((x) => x.kind === "unit").length), rooms = pn("overview.rooms", there.filter((x) => x.kind === "room").length);
  return (
    <>
      <Head title={p("page.overview")} lede={setup?.started_at ? p("overview.runs", { groups, rooms, when: clock(setup.started_at) }) : p("overview.holds", { groups, rooms })}>
        {has("usage") && <OneOf label={p("dash.span")} value={String(length)} onChoose={(to) => setLength(Number(to) as Length)} items={LENGTHS.map((n) => ({ value: String(n), label: p("dash.length", { count: n }) }))} />}
      </Head>
      <Needed connections={has("connections")} told={told} steps={steps} />
      {!setup && !has("connections") && <ReadNotice error={told.error} what={t("read.setup")} />}
      <div className="cp-dash">
        {has("usage") && <><Answered length={length} /><Took length={length} /><Tokens length={length} /><Cost length={length} /><Does length={length} /><Hours length={length} /><Models /><Jobs /><Groups length={length} /></>}
        {has("connections") && <Ways told={told} />}
        {has("health") && <Health />}
        {has("activity") && <Lately called={calledOf(places)} />}
      </div>
    </>
  );
}

/** What somebody has to do and what is not as it should be, or that there is nothing. That is said only once all of it was read. */
function Needed({ connections, told, steps }: { connections: boolean; told: Told; steps: Steps }) {
  const read = useConnections(told, connections), out = read.items.filter((c) => !well(c.state)), every = steps.data?.payload?.items ?? [], left = every.filter((s) => s.state === "open");
  if ((connections && read.isPending) || !steps.isFetched) return null;
  const unread = connections && !!read.error && !read.items.length;
  return (
    <>
      {(out.length > 0 || left.length > 0) && <ul className="cp-needs">
        {out.map((c) => <Need key={c.id} page="connections" to={p("overview.toConnections")} quiet={c.state === "connecting"} says={c.state === "needs_you" && c.kind === "chat" ? p("ways.out") : undefined}>{p(needs(c.state) ? "overview.needs" : `overview.${c.state as "not_working"}`, { name: nameOfWay(c) })}</Need>)}
        {left.length > 0 && <Need page="set-up" to={p("overview.toSetUp")} quiet done={[every.length - left.length, every.length]}>{p("overview.missing", { steps: listed(left.map((s) => p(`step.${s.id}`))) })}</Need>}
      </ul>}
      {unread && <p className="note" role="status">{p("overview.unread")}</p>}
      {connections && !unread && !out.length && !left.length && <p className="cp-well"><Check className="i" aria-hidden="true" />{p(steps.data ? "overview.well" : "overview.reached")}</p>}
      <ReadNotice error={steps.error} what={p("read.steps")} />
    </>
  );
}
const Need = ({ page, to, says, quiet = false, done, children }: { page: PageName; to: string; says?: string | undefined; quiet?: boolean; /** How many of how many. */ done?: [number, number]; children: ReactNode }) => (
  <li data-quiet={quiet || undefined}>
    {!quiet && <TriangleAlert className="i" aria-hidden="true" />}
    <span><b>{children}</b>{says && <span className="small">{says}</span>}{done && <Progress className="cp-far" value={(100 * done[0]) / done[1]} aria-label={p("dash.steps", { done: done[0], all: done[1] })} />}</span>
    <Link to={addressOf(page) as never} className="cp-go">{to}<ArrowRight className="i" aria-hidden="true" /></Link>
  </li>
);

/* what she did */

const COLOURS: Record<keyof Counts, string> = { answered: "var(--c-1)", reflected: "var(--c-2)", own: "var(--c-3)", silent: "var(--c-4)", failed: "var(--bad)" };
const kinds = (): Series[] => DID.map((id) => ({ id, name: p(`dash.did.${id}`), colour: COLOURS[id], hatched: id === "failed" }));
const all = (c: Counts) => DID.reduce((n, did) => n + c[did], 0);
const useCounts = (length: Length) => useQuery(panel.counts(length));
type Of = { length: Length };

/** The asked days without today, which is not over, and as many before them: only whole days are held against each other. Null where the days before were not all recorded. */
function compared<T>(days: T[], length: Length, sum: (some: T[]) => number | null, says: (n: number) => string): Change | null {
  if (days.length < 2 * length) return null;
  const now = sum(days.slice(length, -1)), before = sum(days.slice(1, length));
  return now === null || !before ? null : { now, before, says: p("dash.compared", { now: says(now), before: says(before), count: length - 1 }) };
}

function Answered({ length }: Of) {
  const read = useCounts(length);
  return (
    <Box size={3} title={p("dash.answered")} page="activity"><Shown read={read} what={p("read.counts")} high={150}>{({ days }: PassCounts) => {
      const sum = (some: Counts[]) => some.reduce((n, d) => n + d.answered, 0), asked = days.slice(-length);
      return <Figure value={counted(sum(asked))} change={compared(days, length, sum, counted)} count={length - 1} line={asked.map((d) => d.answered)} />;
    }}</Shown></Box>
  );
}

function Took({ length }: Of) {
  const read = useCounts(length);
  return (
    <Box size={3} title={p("dash.took")} page="activity"><Shown read={read} what={p("read.counts")} high={150}>{({ days, middle_seconds: now, middle_seconds_before: before }: PassCounts) => (
      <Figure value={now === null ? <span className="soft">{p("use.unknown")}</span> : took(now)} missing={now !== null && p("dash.middle")} count={length} line={days.slice(-length).map((d) => d.middle_seconds)}
        change={now && before ? { now, before, slower: true, says: p("dash.comparedMiddle", { now: took(now), before: took(before), count: length }) } : null} />
    )}</Shown></Box>
  );
}

/** The days, or none of them where her record may have begun among those that are compared: a day of nothing and a day before it are answered alike. */
const recorded = (days: Used[]) => (days[0]!.spent.calls || days[1]!.spent.calls ? days : []);

function Tokens({ length }: Of) {
  const read = useDays(2 * length);
  return (
    <Box size={3} title={p("use.tokens")} page="usage"><Shown read={read} what={p("read.usage")} high={150} none={p("use.none")}>{({ items }) => {
      const asked = items.slice(-length), whole = together(asked), tokens = tokensOf(whole);
      return <Figure value={tokens === null ? <span className="soft">{p("use.unknown")}</span> : few(tokens)} missing={whole.untold > 0 && pn("use.untold", whole.untold)} change={compared(recorded(items), length, (d) => tokensOf(together(d)), few)} count={length - 1} line={asked.map((d) => tokensOf(d.spent))} />;
    }}</Shown></Box>
  );
}

function Cost({ length }: Of) {
  const read = useDays(2 * length), listed = together(read.data?.payload.items.slice(-length) ?? [{ day: "", spent: spent([]) }]).listed;
  return (
    <Box size={3} title={p(listed ? "use.costListed" : "use.cost")} page="usage"><Shown read={read} what={p("read.usage")} high={150} none={p("use.none")}>{({ items }) => {
      const asked = items.slice(-length), whole = together(asked), one = together(items).cost, currency = one.length === 1 ? one[0]!.currency : null, inIt = (d: Used[]) => together(d).cost[0]?.amount ?? null;
      return <Figure value={whole.cost.length ? whole.cost.map((c) => money(c.amount, c.currency)).join(" + ") : <span className="soft">{p("use.unpriced")}</span>} missing={whole.cost.length > 0 && whole.unpriced > 0 && p("use.notWhole")}
        change={currency ? compared(recorded(items), length, inIt, (n) => money(n, currency)) : null} count={length - 1} line={currency ? asked.map((d) => inIt([d])) : []} />;
    }}</Shown></Box>
  );
}

const SHOWS = ["did", "tokens", "cost"] as const;
/** Each day, by what she did or by what it took. */
function Does({ length }: Of) {
  const [by, setBy] = useState<(typeof SHOWS)[number]>("did");
  return (
    <Box size={8} title={p("dash.what")} page={by === "did" ? "activity" : "usage"} beside={<OneOf label={p("dash.shows")} value={by} onChoose={setBy} items={SHOWS.map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
      {by === "did" ? <ByKind length={length} /> : <Taken days={length} by={by} />}
    </Box>
  );
}
/** How high the wide chart is, and that beside it. */
const HIGH = 280;
function ByKind({ length }: Of) {
  return (
    <Shown read={useCounts(length)} what={p("read.counts")} high={HIGH + 40}>{({ days, uncounted }: PassCounts) => {
      const asked = days.slice(-length);
      if (!asked.some(all)) return <p className="soft">{p("dash.idle")}</p>;
      return <><Bars open label={p("dash.what")} first={p("use.split.day")} high={HIGH} rows={asked.map((d): Row => ({ ...d, ...named(d.day) }))} series={kinds()} say={counted} />{uncounted > 0 && <p className="small soft">{pn("dash.uncounted", uncounted)}</p>}</>;
    }}</Shown>
  );
}
/** What each of the last days took. */
function Taken({ days, by }: { days: number; by: "tokens" | "cost" }) {
  return <Shown read={useDays(days)} what={p("read.usage")} high={HIGH + 40} none={p("use.none")}>{({ items }) => <DaysTaken days={items} by={by} high={HIGH} />}</Shown>;
}
const oClock = (hour: number) => `${String(hour % 24).padStart(2, "0")}:00`;
function Hours({ length }: Of) {
  const read = useCounts(length), hours = read.data?.payload?.hours ?? [], most = hours.reduce<PassCounts["hours"][number] | null>((a, b) => (!a || all(b) > all(a) ? b : a), null);
  return (
    <Box size={4} title={p("dash.hours")} page="activity" note={most && all(most) > 0 && p("dash.peak", { from: oClock(most.hour), to: oClock(most.hour + 1) })}>
      <Shown read={read} what={p("read.counts")} high={HIGH + 40}>{() => (most && all(most)
        ? <Bars label={p("dash.hours")} first={p("dash.hour")} high={HIGH + 30} rows={hours.map((h): Row => ({ label: oClock(h.hour), times: all(h) }))} series={[{ id: "times", name: p("dash.times"), colour: "var(--c-1)" }]} say={counted} every={[0, 6, 12, 18].map(oClock)} />
        : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}

const month = writer({ month: "long" });
const nameOfMonth = (m: string) => month().format(onDay(dayOfDate(`${m}-15`)));
/** So many models have a colour of their own. The rest are one part. */
const COLOURED = ["var(--c-1)", "var(--c-3)", "var(--c-2)"];
function Models() {
  const now = monthOf(calendarDay(nowMs()));
  return (
    <Box size={4} title={p("dash.models")} page="usage" note={p("dash.monthTokens", { month: nameOfMonth(now) })}>
      <Shown read={useMonth(now, "model")} what={p("read.usage")} high={190} none={p("use.none")}>{({ items }) => {
        const each = items.map((i) => ({ id: i.value!, name: i.value!, value: i.input_tokens + i.output_tokens })).sort((a, b) => b.value - a.value), rest = each.slice(COLOURED.length).reduce((n, m) => n + m.value, 0);
        const parts = [...each.slice(0, COLOURED.length).map((m, i) => ({ ...m, colour: COLOURED[i]! })), ...(rest ? [{ id: "others", name: p("use.others"), value: rest, colour: "var(--c-4)" }] : [])].filter((m) => m.value), untold = items.reduce((n, i) => n + i.calls_without_tokens, 0);
        return <><Ring parts={parts} say={few}><b>{few(parts.reduce((n, m) => n + m.value, 0))}</b><small>{p("use.tokens")}</small></Ring>{untold > 0 && <p className="small soft">{pn("use.untold", untold)}</p>}</>;
      }}</Shown>
    </Box>
  );
}
/** What the calls of this month took, by one thing, as its sums are told: that a month which is not over lacks the sum of private rooms is said on the page of usage. */
function useMonth(month: string, by: "model" | "job") {
  const { data, error, dataUpdatedAt } = useQuery(panel.usage(month, by));
  return { data: data && { payload: data.payload && { ...data.payload, complete: true } }, error, dataUpdatedAt };
}

function Jobs() {
  const now = monthOf(calendarDay(nowMs()));
  return (
    <Box size={4} title={p("dash.jobs")} page="usage" note={p("dash.monthTokens", { month: nameOfMonth(now) })}>
      <Shown read={useMonth(now, "job")} what={p("read.usage")} high={190} none={p("use.none")}>{({ items }) => <Shares say={few} of={items.map((i) => ({ id: i.value!, name: jobName(i.value!), value: i.input_tokens + i.output_tokens })).filter((j) => j.value).sort((a, b) => b.value - a.value).slice(0, 6)} />}</Shown>
    </Box>
  );
}

/** So many groups stand here. */
const MOST = 6;
function Groups({ length }: Of) {
  return (
    <Box size={4} title={p("dash.groups")} page="activity" note={p("dash.groupsNote")}>
      <Shown read={useCounts(length)} what={p("read.counts")} high={190}>{({ units }: PassCounts) => (units.length ? (
        <>
          <Bars across label={p("dash.groups")} first={p("use.split.unit")} high={40 + 44 * Math.min(MOST, units.length)} rows={units.slice(0, MOST).map((u): Row => ({ ...u, label: u.unit_name }))} series={kinds()} say={counted} />
          {units.length > MOST && <p className="small soft">{pn("dash.moreGroups", units.length - MOST)}</p>}
        </>
      ) : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}

/* how she stands */

function Ways({ told }: { told: Told }) {
  const read = useConnections(told), shown = read.items.filter((c) => c.state !== "not_set_up");
  return (
    <Box size={4} title={p("page.connections")} page="connections"><Shown read={read} what={p("read.connections")} high={260}>{() => (
      <ul className="cp-list">{shown.map((c) => (
        <li key={c.id}>
          <HoverCard>
            <HoverCardTrigger render={<Link to={addressOf("connections") as never} className="cp-who" />}><MarkOf id={c.id} kind={c.kind} />{nameOfWay(c)}</HoverCardTrigger>
            <HoverCardContent align="start"><b>{nameOfWay(c)}</b><Separator /><Facts all={[[p("ways.account"), c.account], [p("ways.since"), c.since && clock(c.since)], [p("ways.key"), c.credential && clock(c.credential.since)]]} /></HoverCardContent>
          </HoverCard>
          <span className="small soft">{c.kind === "chat" && (c.last_written_at ? age(c.last_written_at) : p("dash.unwritten"))}</span>
          <Stands state={c.state} />
        </li>
      ))}</ul>
    )}</Shown></Box>
  );
}

const MOODS: Record<PartState, [Mood, typeof Check]> = { ok: ["ok", Check], degraded: ["soft", Timer], unavailable: ["bad", X], unknown: ["soft", CircleQuestionMark] };
function Health() {
  const read = useQuery(q.health), now = useNow();
  return (
    <Box size={4} title={p("page.health")} page="health"><Shown read={read} what={t("read.health")} high={260} none={t("status.nothing")}>{() => {
      const parts = atPresent(read.data!, now), good = parts.filter((x) => x.state === "ok").length;
      return (
        <>
          <p className="cp-says">{saying(parts)[0]}</p>
          <Progress value={(100 * good) / parts.length} aria-label={p("dash.worksOf", { count: good, all: parts.length })} />
          <p className="small soft cp-under">{p("dash.worksOf", { count: good, all: parts.length })}</p>
          <ul className="cp-list">{grouped(parts).map(([group, some]) => { const bad = some.filter((x) => x.state !== "ok"), worst = (["unavailable", "degraded", "unknown"] as const).find((s) => bad.some((x) => x.state === s)) ?? "ok", [mood, mark] = MOODS[worst]; return <li key={group}><span>{t(`status.group.${group}`)}</span><span className="small soft">{bad.length > 0 && listed(bad.map(nameOf))}</span><Is mood={mood} mark={mark}>{t(`status.is.${worst}`)}</Is></li>; })}</ul>
        </>
      );
    }}</Shown></Box>
  );
}

/** How many of the last changes stand here. */
const LAST = 6;
function Lately({ called }: { called: string }) {
  const read = useInfiniteQuery(panel.changed({})), first = read.data?.pages[0];
  return (
    <Box size={4} title={p("overview.changes")} page="activity"><Shown read={{ data: first, error: read.error, dataUpdatedAt: read.dataUpdatedAt }} what={p("read.changed")} high={260}>{({ items }) => (
      <ol className="cp-lately">{items.slice(0, LAST).map((c) => <li key={c.id} data-failed={c.outcome === "failed" || undefined}><span><ChangeLine of={c} called={called} />{c.outcome === "failed" && <> <Is mood="bad">{p("did.outcome.failed")}</Is></>}</span><span className="small soft">{clock(c.at)} · {whoOf(c)}</span></li>)}</ol>
    )}</Shown></Box>
  );
}
