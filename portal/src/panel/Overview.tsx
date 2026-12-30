import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowRight, Check, CircleDashed, CircleQuestionMark, Timer, TriangleAlert } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Unserved } from "../api/client";
import { isHere, type Place } from "../api/managed";
import { panel, type Connection, type Whose } from "../api/panel";
import { q } from "../api/queries";
import { listed, parts, t } from "../i18n";
import { useNow } from "../now";
import { onPhone } from "../shell/phone";
import { As, howMany } from "../status/stands";
import { atPresent, grouped, herState, standOf, type Stand } from "../status/vitals";
import { meaning } from "../status/why";
import { nameOf, saying, sentences } from "../status/words";
import { ReadNotice } from "../threads/ReadNotice";
import { age, calendarDay, clock } from "../time";
import { addressOfEntry } from "./AuditLog";
import { answers, besideWays, useConnections } from "./connected";
import { addressOfWay, atHost, MarkOf, nameOfWay, whyOut } from "./Connections";
import { Box, briefly, InShort, Shown } from "./dash";
import { howSheIs, type How as Said } from "./how";
import { PanelLink } from "./link";
import type { PageName } from "./names";
import { Busy, Charts, Numbers, WentTo } from "./OverviewBusy";
import { addressOf, onIt, whoseChanges, type usePages, type useSetup } from "./pages";
import { byNeed, Head, Is, Stands, well, type Mood } from "./parts";
import { useSteadyRead } from "./steady";
import { ChangeLine, Ended, wentWell, whoOf } from "./told";
import { p, pn } from "./words";

export { WentTo };

type Told = ReturnType<typeof useSetup>;
type Steps = ReturnType<typeof usePages>["steps"];
type Ways = ReturnType<typeof useConnections>;
/** How she is, in one sentence and with whatever needs somebody; then how each connection and part stands, how busy she was, what it took, and the last changes. Each part is for whoever may open its page. */
export function Overview({ places, told, pages, steps }: { places: Place[]; told: Told; pages: PageName[]; steps: Steps }) {
  const { setup } = told, has = (page: PageName) => pages.includes(page), there = places.filter((x) => !x.retired && isHere(x)), groups = pn("overview.groups", there.filter((x) => x.kind === "unit").length), rooms = pn("overview.rooms", there.filter((x) => x.kind === "room").length);
  const ways = useConnections(told, has("connections")), health = useSteadyRead(useQuery({ ...q.health, enabled: has("health") })), changes = useChanges(whoseChanges(places)), now = useNow(), today = calendarDay(now), room = useRef<HTMLDivElement>(null), wide = useWide(room), phone = onPhone.use();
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
  <li data-quiet={quiet || undefined}><PanelLink to={at}>
    {!quiet && <TriangleAlert className="i" aria-hidden="true" />}
    <span><b>{children}</b>{says && <span className="small">{says}</span>}</span>
    <span className="cp-go">{to}<ArrowRight className="i" aria-hidden="true" /></span>
  </PanelLink></li>
);

/* how she stands */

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

/** How many of the last changes stand here. */
const LAST = 6;
const useChanges = (whose: Whose | null) => useSteadyRead(useInfiniteQuery({ ...panel.changed(whose, {}), enabled: !!whose }));
function Lately({ read }: { read: ReturnType<typeof useChanges> }) {
  const first = read.data?.pages[0];
  return (
    <Box size={6} title={p("overview.changes")} page="audit-log" lately brief={briefly({ ...read, data: first }, () => { const last = first?.payload?.items[0]; return last && parts([clock(last.at), whoOf(last)]); })}><Shown read={{ ...read, data: first }} what={p("read.changed")} high={260}>{({ items }) => (
      <ol className="cp-lately">{items.slice(0, LAST).map((c) => <li key={c.id}><PanelLink to={addressOfEntry(c)} className="cp-over"><ChangeLine of={c} /></PanelLink><span className="small soft">{parts([clock(c.at), whoOf(c)])}</span>{/* By its name alone each would be taken for done. */ !wentWell(c) && <Ended row={c} />}</li>)}</ol>
    )}</Shown></Box>
  );
}
