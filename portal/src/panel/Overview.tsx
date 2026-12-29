import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, CircleDashed, CircleQuestionMark, Timer, TriangleAlert } from "lucide-react";
import { memo, useContext, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { isHere, type Place } from "../api/managed";
import { DID, LENGTHS, panel, type Connection, type Counts, type Length, type PassCounts, type UsageItem, type Whose } from "../api/panel";
import { Unserved } from "../api/client";
import { q } from "../api/queries";
import { listed, parts, t } from "../i18n";
import { useNow } from "../now";
import { OneOf } from "../shell/OneOf";
import { onPhone } from "../shell/phone";
import { As, howMany } from "../status/stands";
import { atPresent, grouped, herState, standOf, type Stand } from "../status/vitals";
import { meaning } from "../status/why";
import { nameOf, saying, sentences } from "../status/words";
import { ReadNotice } from "../threads/ReadNotice";
import { age, calendarDay, clock } from "../time";
import { addressOfEntry } from "./AuditLog";
import { ChangeLine, Ended, wentWell, whoOf } from "./told";
import type { Row, Series } from "./charts";
import { answers, besideWays, useConnections } from "./connected";
import { addressOfWay, atHost, MarkOf, nameOfWay, whyOut } from "./Connections";
import { Bars, Box, Figure, InShort, Missing, Shares, Shown, type Change } from "./dash";
import { DaysTaken, evenly, named } from "./DaysTaken";
import { howSheIs, type How as Said } from "./how";
import type { PageName } from "./names";
import { addressOf, onIt, whoseChanges, type usePages, type useSetup } from "./pages";
import { byNeed, counted, few, Head, Is, jobName, money, Stands, tokensOf, took, well, type Mood } from "./parts";
import { useSteady } from "./steady";
import { together, useDays, type Used } from "./used";
import { useView } from "./view";
import { p, pn } from "./words";

type Told = ReturnType<typeof useSetup>;
type Steps = ReturnType<typeof usePages>["steps"];
type Ways = ReturnType<typeof useConnections>;
/** How she is, in one sentence and with whatever needs somebody; then how each connection and part stands, how busy she was, what it took, and the last changes. Each part is for whoever may open its page. */
export function Overview({ places, told, pages, steps }: { places: Place[]; told: Told; pages: PageName[]; steps: Steps }) {
  const { setup } = told, has = (page: PageName) => pages.includes(page), there = places.filter((x) => !x.retired && isHere(x)), groups = pn("overview.groups", there.filter((x) => x.kind === "unit").length), rooms = pn("overview.rooms", there.filter((x) => x.kind === "room").length);
  const ways = useConnections(told, has("connections")), health = useSteady(useQuery({ ...q.health, enabled: has("health") })), changes = useChanges(whoseChanges(places)), now = useNow(), today = calendarDay(now), room = useRef<HTMLDivElement>(null), wide = useWide(room), phone = onPhone.use();
  // Until all of them have answered once nothing is said, and what lies below waits with it: it would be pushed down by what comes.
  const waits = (has("connections") && !ways.isFetched) || (has("health") && !health.isFetched) || (has("audit-log") && !changes.isFetched) || !steps.isFetched;
  // The last changes stand beside how she is where there is room for three, and else come last: read, heard and walked through in that same order.
  const lately = has("audit-log") && !(changes.error instanceof Unserved) && <Lately read={changes} />;
  // What this Nora has no route for is no fault of hers, and nothing is said of it here. Its own page does.
  const unserved = (error: unknown) => error instanceof Unserved, every = steps.data?.payload?.items ?? (unserved(steps.error) ? [] : null), telling = has("connections") && !unserved(ways.error);
  return (
    <>
      <Head title={p("page.overview")} lede={setup?.started_at ? p("overview.runs", { groups, rooms, when: clock(setup.started_at) }) : p("overview.holds", { groups, rooms })} />
      <div ref={room}>
        {waits ? <Shown read={{ data: undefined, error: null, dataUpdatedAt: 0 }} what={p("page.overview")} high={620}>{() => null}</Shown> : (
          <>
            <How every={every?.length ?? 0} others={ways.others} toModel={toModel(ways.items, told.keys, onIt(places, "manage_settings"))} how={howSheIs({ her: unserved(health.error) ? "unserved" : herState(health, now), parts: health.data ? atPresent(health.data, now) : null, ways: ways.data ? ways.items : null, theirs: telling, steps: every, old: [health.error, telling && ways.error, steps.error].some((e) => e && !unserved(e)) })} />
            {!unserved(steps.error) && <ReadNotice error={steps.error} what={p("read.steps")} />}
            {!setup && !has("connections") && <ReadNotice error={told.error} what={t("read.setup")} />}
            {phone ? (
              <InShort value={true}>
                {has("usage") && <Numbers today={today} />}
                <div className="cp-folds">
                  {has("connections") && <Ways read={ways} />}
                  {has("health") && <Health read={health} ways={ways.items} now={now} />}
                  {has("usage") && <Charts today={today} />}
                  {lately}
                </div>
              </InShort>
            ) : <div className="cp-dash" data-wide={wide || undefined}>
              {has("connections") && <Ways read={ways} />}
              {has("health") && <Health read={health} ways={ways.items} now={now} />}
              {wide && lately}
              {has("usage") && <Busy today={today} />}
              {!wide && lately}
            </div>}
          </>
        )}
      </div>
    </>
  );
}
/** How wide it has to be for three cards side by side, in px. */
const THREE = 1300;
function useWide(room: RefObject<HTMLElement | null>) {
  const [wide, setWide] = useState(false);
  useLayoutEffect(() => {
    const look = () => setWide((room.current?.clientWidth ?? 0) >= THREE), watch = new ResizeObserver(look);
    look();
    watch.observe(room.current!);
    return () => watch.disconnect();
  }, [room]);
  return wide;
}

const MARKS: Record<Said["mark"], [Mood, typeof Check]> = { ok: ["ok", Check], bad: ["bad", TriangleAlert], slow: ["soft", Timer], open: ["soft", CircleDashed], unknown: ["soft", CircleQuestionMark] };
type ToModel = { at: string; to: string; name: string; says: string } | null;
/** The way to a model for a Nora who has none, for whoever manages her keys. Who may not change her settings can give the key of a provider alone, and only where there is none. */
function toModel(ways: Connection[], keys: boolean, sets: boolean): ToModel {
  const ready = ways.some((c) => c.kind === "models" && c.credential);
  if (!keys || (ready && !sets)) return null;
  return sets ? { at: "/panel/set-up/model", to: p("overview.toSetUp"), name: p("overview.choose"), says: p(ready ? "overview.chooseReady" : "overview.chooseKey") } : { at: addressOf("connections"), to: p("overview.toConnections"), name: p("overview.giveKey"), says: p("overview.giveKeyNote") };
}
/** One sentence on how she is, and below it a row for each thing that needs somebody. */
function How({ how: { mark, says, none, down, out: ways, left: all }, every, others, toModel }: { how: Said; every: number; others: boolean; toModel: ToModel }) {
  // The step for a model, and the key that its provider lacks, are one row already where that or the provider has one.
  const [mood, Mark] = MARKS[mark], model = none && toModel, left = model || ways.some(answers) ? all.filter((s) => s.id !== "model") : all, out = model ? ways.filter((c) => c.kind !== "models" || c.state !== "no_key") : ways;
  return (
    <>
      {says && <p className="cp-how" data-mood={mood} role="status"><Mark className="i" aria-hidden="true" />{says}</p>}
      {(model || down.length + out.length + left.length > 0) && <ul className="cp-needs">
        {model && <Need at={model.at} to={model.to} says={model.says}>{model.name}</Need>}
        {down.map((x) => <Need key={x.id} page="health" to={p("overview.toHealth")} says={meaning(x)}>{saying([x])[0]}</Need>)}
        {out.map((c) => <Need key={c.id} at={addressOfWay(c.id)} to={p("overview.toConnections")} says={sentences([whyOut(c), !others && atHost(c)])}>{p(c.state === "needs_you" && c.kind !== "chat" ? "overview.refused" : c.state === "needs_you" || c.state === "waiting" ? "overview.needs" : `overview.${c.state as "not_working" | "no_key" | "paused"}`, { name: nameOfWay(c) })}</Need>)}
        {left.length > 0 && <Need page="set-up" to={p("overview.toSetUp")} quiet says={p("overview.done", { done: every - all.length, all: every })}>{p("overview.missing", { steps: listed(left.map((s) => p(`step.${s.id}`))) })}</Need>}
      </ul>}
    </>
  );
}
/** All of it leads to where it is mended. */
const Need = ({ page = "connections", at = addressOf(page), to, says, quiet = false, children }: { page?: PageName; at?: string; to: string; says?: string | undefined; quiet?: boolean; children: ReactNode }) => (
  <li data-quiet={quiet || undefined}><Link to={at as never}>
    {!quiet && <TriangleAlert className="i" aria-hidden="true" />}
    <span><b>{children}</b>{says && <span className="small">{says}</span>}</span>
    <span className="cp-go">{to}<ArrowRight className="i" aria-hidden="true" /></span>
  </Link></li>
);

/* how she stands */

/** What a folded card says of what was read. That it can't be read is said there too, or from when it is what is said, for nobody would unfold it to find that out. */
const briefly = (read: { data?: unknown; error: unknown; dataUpdatedAt: number }, of: () => ReactNode = () => null): ReactNode => {
  if (!read.data) return read.error ? <Missing /> : null;
  return read.error ? <>{of()}<span className="cp-from">{p("bar.from", { time: clock(new Date(read.dataUpdatedAt).toISOString()) })}</span></> : of();
};
function Ways({ read }: { read: Ways }) {
  return (
    <Box size={6} title={p("page.connections")} page="connections" brief={briefly(read, () => { const off = read.items.filter((c) => !well(c.state)).length; return off ? <Is mood="bad">{pn("bar.look", off)}</Is> : p("bar.used", { count: read.items.filter((c) => c.state !== "not_set_up").length }); })}><Shown read={read} what={p("read.connections")} high={260}>{() => (
      <ul className="cp-list">{byNeed(read.items.filter((c) => c.state !== "not_set_up")).map((c) => (
        <li key={c.id}>
          <span className="cp-who"><MarkOf id={c.id} kind={c.kind} />{nameOfWay(c)}</span>
          <span className="small soft">{c.kind === "chat" && (c.last_written_at ? age(c.last_written_at) : p("dash.unwritten"))}</span>
          <Stands way={c} />
        </li>
      ))}</ul>
    )}</Shown></Box>
  );
}

const NOT_WELL: Stand[] = ["down", "needs_you", "slow", "unchecked"];
/** Each part that is not well by itself, and the rest by what they are for. All of them are counted and named, also one that her connections tell of beside it, so that the number is the one of Health and what is missing from it stands below. */
function Health({ read, ways, now }: { read: { data?: Parameters<typeof atPresent>[0] | undefined; error: unknown; dataUpdatedAt: number }; ways: Connection[]; now: number }) {
  const parts = read.data ? besideWays(atPresent(read.data, now), ways) : [], bad = NOT_WELL.flatMap((stand) => parts.filter((x) => standOf(x) === stand));
  return (
    <Box size={6} title={p("page.health")} page="health" brief={briefly(/* How she is now is not told by how she was. */ read.error ? { ...read, data: undefined } : read, () => howMany(parts))}><Shown read={read} what={t("read.health")} high={260} none={t("status.nothing")}>{() => {
      const row = (id: string, name: string, stand: Stand) => <li key={id}><span>{name}</span><As stand={stand} /></li>;
      return (
        <>
          <p className="small soft">{howMany(parts)}</p>
          <ul className="cp-list">{bad.map((x) => row(x.id, nameOf(x), standOf(x)))}{grouped(parts).filter(([, some]) => some.every((x) => x.state === "ok")).map(([group]) => row(group, t(`status.group.${group}`), "works"))}</ul>
        </>
      );
    }}</Shown></Box>
  );
}

/* what she did */

/** A colour is one kind of thing she did, and stands beside one that is lighter or darker. What she chose not to say is hollow, and what failed is hatched. */
const COLOURS: Record<keyof Counts, string> = { answered: "var(--c-1)", reflected: "var(--c-2)", own: "var(--c-3)", silent: "var(--c-4)", failed: "var(--bad)" };
const kinds = (): Series[] => DID.map((id) => ({ id, name: p(`dash.did.${id}`), colour: COLOURS[id], ...(id === "failed" && { look: "hatched" as const }), ...(id === "silent" && { look: "hollow" as const }) }));
const all = (c: Counts) => DID.reduce((n, did) => n + c[did], 0);
type Of = { length: Length };

/** Over how many days it is told how busy she was. */
const useLength = (): [Length, ReturnType<typeof useView>[1]] => { const [view, show] = useView(); return [LENGTHS.find((n) => String(n) === view.days) ?? LENGTHS[0], show]; };
/** Drawn again with a new answer or a new day, and not each time the page tells the time: a chart takes long to draw. */
type OfDay = { today: number };
/** How busy she was and what that took, over the days that are chosen here for all of it. */
const Busy = ({ today }: OfDay) => <><Numbers today={today} /><Charts today={today} /></>;
/** What it comes to, below the days that are chosen. */
const Numbers = memo(function Numbers(_: OfDay) {
  const [length, show] = useLength();
  return (
    <>
      <div className="cp-when">
        <h2>{p(useContext(InShort) ? "dash.busyShort" : "dash.busy")}</h2>
        <OneOf label={p("dash.span")} value={String(length)} onChoose={(to) => show({ days: to === String(LENGTHS[0]) ? undefined : to })} items={LENGTHS.map((n) => ({ value: String(n), label: p("dash.length", { count: n }) }))} />
      </div>
      <Unread length={length} />
      <Figures length={length} />
    </>
  );
});
/** Why what is made of these days can't be read, once for all of it: two reads tell it, and seven figures and cards are drawn from them. */
function Unread({ length }: Of) {
  const split = useSplit(), did = useSteady(useQuery(panel.counts(length))), took = useSteady(useDays(length)), went = useSteady(useQuery({ ...panel.usage(length, split), enabled: false })), one = took.error ? took : went;
  const shownAt = (read: { data?: unknown; dataUpdatedAt: number }) => (read.data ? read.dataUpdatedAt : undefined), alike = !!did.error && !!one.error && (did.error as Error).constructor === (one.error as Error).constructor && !did.data === !one.data;
  if (alike) return <ReadNotice error={did.error} what={p("read.busy")} shownAt={did.data && one.data ? Math.min(did.dataUpdatedAt, one.dataUpdatedAt) : undefined} />;
  return <><ReadNotice error={did.error} what={p("read.counts")} shownAt={shownAt(did)} /><ReadNotice error={one.error} what={p("read.usage")} shownAt={shownAt(one)} /></>;
}
/** How it went, day by day and by what it was for. */
const Charts = memo(function Charts(_: OfDay) {
  const [length] = useLength();
  return <><Does length={length} /><Hours length={length} /><Went length={length} /><Groups length={length} /></>;
});

/** The full days of those asked for, as many as there are, and those before them: today is not over, so it is in neither. */
const full = <T,>(days: T[], length: Length) => days.slice(-length, -1);
const earlier = <T,>(days: T[], length: Length) => days.slice(-2 * length + 1, -length);
/** The one beside the other. Null where the days before were not all recorded. */
function compared<T>(days: T[], length: Length, sum: (some: T[]) => number | null): Change | null {
  if (earlier(days, length).length < length - 1) return null;
  const now = sum(full(days, length)), before = sum(earlier(days, length));
  return now === null || !before ? null : { now, before };
}
/** The days from the first on which anything was used. One of nothing and one before her record are answered alike. */
const recorded = (days: Used[]) => { const first = days.findIndex((d) => d.spent.calls); return first < 0 ? [] : days.slice(first); };
/** Of how many full days a figure is, and what it was in as many before. */
const covers = (days: number, before: string | null) => (days ? (before === null ? pn("dash.fullOnly", days) : p("dash.full", { count: days, before })) : p("dash.noFull"));

/** What the days come to, side by side: how many answers, how fast, and what for. */
function Figures({ length }: Of) {
  const did = useQuery(panel.counts(length)), taken = useDays(length);
  return (
    <div className={useContext(InShort) ? "cp-tiles" : "cp-figures"}>
      <Figure name="answered" title={p("dash.answered")} page="audit-log"><Shown told read={did} what={p("read.counts")} high={120}>{({ days }: PassCounts) => {
        const sum = (some: Counts[]) => some.reduce((n, d) => n + d.answered, 0), change = compared(days, length, sum), whole = full(days, length);
        return <Figure.Told value={whole.length ? counted(sum(whole)) : <span className="soft">{p("use.unknown")}</span>} change={change} says={covers(whole.length, change && counted(change.before))} line={{ label: p("dash.answered"), days: whole.map((d) => [d.date, d.answered]), say: counted }} />;
      }}</Shown></Figure>
      <Figure name="took" title={p("dash.took")} page="audit-log"><Shown told read={did} what={p("read.counts")} high={120}>{({ days, middle_seconds: now, middle_seconds_before: before }: PassCounts) => (
        <Figure.Told value={now === null ? <span className="soft">{p("use.unknown")}</span> : took(now)} change={now && before ? { now, before, slower: true } : null} says={before ? pn("dash.before", Math.min(length, days.length - length), { before: took(before) }) : null} more={now !== null && p("dash.half")}
          line={{ label: p("dash.took"), days: full(days, length).map((d) => [d.date, d.middle_seconds]), say: took }} />
      )}</Shown></Figure>
      <Cost taken={taken} length={length} />
      {!useContext(InShort) && <p className="small soft">{p("dash.outside")}</p>}
    </div>
  );
}
function Cost({ taken, length }: Of & { taken: ReturnType<typeof useDays> }) {
  const days = recorded(taken.data?.payload.items ?? []), some = full(days, length), whole = together(some);
  return (
    <Figure name="cost" title={p(together(some.length ? some : days).listed ? "use.costListed" : "use.cost")} page="usage"><Shown told read={taken} what={p("read.usage")} high={120} none={p("use.none")}>{() => {
      const one = together(days).cost, currency = one.length === 1 ? one[0]!.currency : null, tokens = tokensOf(whole);
      const change = currency ? compared(days, length, (d) => together(d).cost[0]?.amount ?? null) : null, was = compared(days, length, (d) => tokensOf(together(d))), lacks = (of: typeof whole) => of.unpriced + of.untold > 0, before = change && lacks(together(earlier(days, length)));
      return (
        <Figure.Told value={whole.cost.length ? whole.cost.map((c) => money(c.amount, c.currency)).join(" + ") : <span className="soft">{p(some.length ? "use.unpriced" : "use.unknown")}</span>} change={change}
          says={covers(some.length, change && money(change.before, currency!))}
          lacks={lacks(whole) || !!before} more={some.length > 0 && <>{parts([tokens === null ? p("did.untold") : p("dash.tokens", { count: few(tokens) }), was && pn("dash.before", length - 1, { before: few(was.before) })])}{(lacks(whole) || before) && <><br />{p(lacks(whole) ? "use.notWhole" : "dash.missingBefore")}</>}</>} />
      );
    }}</Shown></Figure>
  );
}

const SHOWS = ["did", "tokens", "cost"] as const;
/** Each day, by what she did or by what it took. */
function Does({ length }: Of) {
  const [view, show] = useView(), by = SHOWS.find((x) => x === view.show) ?? "did", read = useSteady(useQuery(panel.counts(length))), failed = read.data?.payload?.days.slice(-length).reduce((n, d) => n + d.failed, 0);
  return (
    <Box size={8} title={p("dash.what")} brief={briefly(read, () => !!failed && p("bar.failed", { count: failed }))} page={by === "did" ? "audit-log" : "usage"} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ show: to === "did" ? undefined : to })} items={SHOWS.map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
      {by === "did" ? <ByKind length={length} /> : <Taken length={length} by={by} />}
    </Box>
  );
}
/** How high the wide chart is, and that beside it. */
const HIGH = 280;
function ByKind({ length }: Of) {
  return (
    <Shown told read={useQuery(panel.counts(length))} what={p("read.counts")} high={HIGH + 40}>{({ days, uncounted }: PassCounts) => {
      const asked = days.slice(-length);
      if (!asked.some(all)) return <p className="soft">{p("dash.idle")}</p>;
      const failed = asked.reduce((n, d) => n + d.failed, 0), rows = asked.map((d): Row => ({ ...d, ...named(d.date) }));
      return <><Bars open label={p("dash.what")} first={p("use.split.day")} high={HIGH} rows={rows} every={evenly(rows)} series={kinds()} say={counted} />{(failed > 0 || uncounted > 0) && <p className="small soft">{failed > 0 && <>{pn("dash.failed", failed)} <Link to={addressOf("audit-log") as never} search={{ outcome: "failed" } as never} className="cp-go">{p("dash.seeFailed")}<ArrowRight className="i" aria-hidden="true" /></Link></>} {uncounted > 0 && pn("dash.uncounted", uncounted)}</p>}</>;
    }}</Shown>
  );
}
/** What each of the last days took. */
function Taken({ length, by }: Of & { by: "tokens" | "cost" }) {
  return <Shown told read={useDays(length)} what={p("read.usage")} high={HIGH + 40} none={p("use.none")}>{({ items }) => <DaysTaken days={items.slice(-length)} by={by} high={HIGH} />}</Shown>;
}
const oClock = (hour: number) => `${String(hour % 24).padStart(2, "0")}:00`;
function Hours({ length }: Of) {
  const read = useSteady(useQuery(panel.counts(length))), hours = read.data?.payload?.hours ?? [], most = hours.reduce<PassCounts["hours"][number] | null>((a, b) => (!a || all(b) > all(a) ? b : a), null);
  // Over as many days as there are, for her record may be younger than what was asked for.
  const over = Math.max(1, Math.min(length, read.data?.payload?.days.length ?? length));
  return (
    <Box size={4} title={p("dash.hours")} page="audit-log" note={most && all(most) > 0 && p("dash.average", { from: oClock(most.hour), to: oClock(most.hour + 1) })} brief={briefly(read, () => most && all(most) > 0 && `${oClock(most.hour)}–${oClock(most.hour + 1)}`)}>
      <Shown told read={read} what={p("read.counts")} high={HIGH + 40}>{() => (most && all(most)
        ? <Bars open label={p("dash.hours")} first={p("dash.hour")} high={HIGH} rows={hours.map((h): Row => ({ label: oClock(h.hour), times: Math.round((10 * all(h)) / over) / 10 }))} series={[{ id: "times", name: p("dash.perDay"), colour: "var(--c-1)" }]} say={counted} broken every={[0, 6, 12, 18].map(oClock)} />
        : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}

const WENT = ["job", "model"] as const, useSplit = () => { const [{ split }] = useView(); return WENT.find((x) => x === split) ?? "job"; };
/** What the tokens of these days went to, by the job or by the model. */
function Went({ length }: Of) {
  // Folded it is not asked for, so its line has something to say only once it was, and could not be read.
  const [, show] = useView(), by = useSplit(), read = useSteady(useQuery({ ...panel.usage(length, by), enabled: false }));
  return (
    <Box size={6} title={p("dash.went")} page="usage" brief={briefly(read)} note={p("dash.wentNote", { count: length })} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ split: to === "job" ? undefined : to })} items={WENT.map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
      <WentBy length={length} by={by} />
    </Box>
  );
}
/** Read once it is to be seen. */
function WentBy({ length, by }: Of & { by: (typeof WENT)[number] }) {
  const { data, error, isFetched, dataUpdatedAt } = useQuery(panel.usage(length, by));
  // What it leaves out by its nature is said at the figures, once for all of them.
  return <Shown told read={{ data: data && { payload: data.payload && { ...data.payload, complete: true } }, error, isFetched, dataUpdatedAt }} what={p("read.usage")} high={190} none={p("use.none")}>{({ items }) => <WentTo items={items} by={by} />}</Shown>;
}
/** So many stand by themselves. The rest are one part, and a share is of all of them. */
const MOST = 6;
export function WentTo({ items, by, most = MOST, said = false }: { items: UsageItem[]; by: "job" | "model"; most?: number; /** That what is missing stands on the page already. */ said?: boolean }) {
  const each = items.map((i) => ({ id: i.value!, name: by === "job" ? jobName(i.value!) : i.value!, value: i.input_tokens + i.output_tokens })).filter((x) => x.value).sort((a, b) => b.value - a.value);
  const cut = each.length > most ? most - 1 : most, rest = each.slice(cut).reduce((n, x) => n + x.value, 0), untold = items.reduce((n, i) => n + i.calls_without_tokens, 0);
  return <><Shares say={few} long={by === "model"} of={[...each.slice(0, cut), ...(rest ? [{ id: "others", name: p("use.others"), value: rest }] : [])]} />{!said && untold > 0 && <p className="small soft">{pn("use.untold", untold)}</p>}</>;
}

function Groups({ length }: Of) {
  const read = useSteady(useQuery(panel.counts(length)));
  return (
    <Box size={6} title={p("dash.groups")} page="audit-log" brief={briefly(read, () => read.data?.payload && counted(read.data.payload.units.length))}>
      <Shown told read={read} what={p("read.counts")} high={190}>{({ units }: PassCounts) => (units.length ? (
        <>
          <Bars across open label={p("dash.groups")} first={p("use.split.unit")} high={40 + 44 * Math.min(MOST, units.length)} rows={units.slice(0, MOST).map((u): Row => ({ ...u, label: u.unit_name }))} series={kinds()} say={counted} />
          {units.length > MOST && <p className="small soft">{pn("dash.moreGroups", units.length - MOST)}</p>}
        </>
      ) : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}

/** How many of the last changes stand here. */
const LAST = 6;
const useChanges = (whose: Whose | null) => useSteady(useInfiniteQuery({ ...panel.changed(whose, {}), enabled: !!whose }));
function Lately({ read }: { read: ReturnType<typeof useChanges> }) {
  const first = read.data?.pages[0];
  return (
    <Box size={6} title={p("overview.changes")} page="audit-log" lately brief={briefly({ ...read, data: first }, () => { const last = first?.payload?.items[0]; return last && parts([clock(last.at), whoOf(last)]); })}><Shown read={{ ...read, data: first }} what={p("read.changed")} high={260}>{({ items }) => (
      <ol className="cp-lately">{items.slice(0, LAST).map((c) => <li key={c.id}><Link to={addressOfEntry(c) as never} className="cp-over"><ChangeLine of={c} /></Link><span className="small soft">{parts([clock(c.at), whoOf(c)])}</span>{/* By its name alone each would be taken for done. */ !wentWell(c) && <Ended row={c} />}</li>)}</ol>
    )}</Shown></Box>
  );
}
