import { useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeft, ArrowRight, AudioLines, BrainCircuit, CircleQuestionMark, FileText, Monitor, Music, Plug, Send, Share2, Users, Vote, Wrench, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import type { Place } from "../api/managed";
import { panel, toPass, type Changed, type Pass, type PassItem, type PassWhole, type Whose } from "../api/panel";
import { listed, parts, t } from "../i18n";
import { platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { calendarDay, clock, dayHeading, hourMinute, onDay } from "../time";
import { called, ChangeLine, Ended, isRates, useFromTo, whoOf } from "./Activity";
import { addressOfWay, nameOfService } from "./Connections";
import type { PageName } from "./names";
import { onIt, whoseChanges } from "./pages";
import { Cost, Facts, few, Head, Is, jobName, took } from "./parts";
import { addressOfPrice } from "./Price";
import { addressOfPlace } from "./registry";
import { spentOn } from "./used";
import { useCameFrom } from "./view";
import { p, pn, type Word } from "./words";

/** The day and the minute, however long ago it is. */
const when = (at: string) => [dayHeading(onDay(calendarDay(Date.parse(at)))), hourMinute(Date.parse(at))];
const Back = () => <Link to={"/panel/activity" as never} search={useCameFrom("/panel/activity") as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p("page.activity")}</Link>;

/** One thing of the list, with all that may be told of it. */
export function DeedPage({ item, places, pages }: { item: string; places: Place[]; pages: PageName[] }) {
  const what = item.startsWith("change-") ? "change" : item.startsWith("pass-") ? "pass" : null, id = item.slice(item.indexOf("-") + 1);
  return <><Back />{what === "pass" && onIt(places, "manage_settings") ? <OnePass key={id} id={id} /> : what === "change" ? <OneChange key={id} id={id} places={places} pages={pages} /> : <><Head title={p("page.activity")} /><p className="soft">{p("deed.unknown")}</p></>}</>;
}

type Alone = { data?: unknown; error: unknown };
/** One as the list has it that led here, until all of it is read. */
const useKept = <T extends { id: string }>(list: ["passes"] | ["changed", Whose | null], id: string) => useQueryClient().getQueriesData<InfiniteData<{ payload: { items: T[] } | null }>>({ queryKey: ["managed", "panel", ...list] }).flatMap(([, all]) => all?.pages ?? []).flatMap((page) => page.payload?.items ?? []).find((x) => x.id === id);
/** While it is read, and where it can't be. */
const Lacks = ({ read, what }: { read: Alone; what: string }) => (
  <><Head title={p("page.activity")} />{read.error ? <ReadNotice error={read.error} what={what} /> : read.data ? <p className="soft">{p("deed.unknown")}</p> : <Waiting what={what} many={5} />}</>
);

function OnePass({ id }: { id: string }) {
  const read = useQuery(panel.pass(id)), phone = onPhone.use(), kept = useKept<Pass>(["passes"], id), whole = read.data?.payload ?? null, of: PassItem | undefined = whole ?? kept?.of;
  if (!of) return <Lacks read={read} what={p("read.deeds")} />;
  const row = toPass(of), spent = whole && spentOn(whole);
  const order = (
    <div key="order">
      {whole ? <><h2>{p("deed.order")}</h2><InOrder of={whole} /></> : read.isPending ? <Waiting what={p("read.order")} many={4} /> : <ReadNotice error={read.error} what={p("read.order")} />}
      <p className="small soft">{p("deed.never")}</p>
    </div>
  );
  return (
    <>
      <Head title={called(row)} lede={parts([row.group.name ?? t("room.unnamed"), ...when(of.began_at)])}><Ended row={row} /></Head>
      <div className="cp-one-way">
        {!phone && order}
        <aside>
          <h2>{p("deed.whole")}</h2>
          <Facts all={[
            [p("did.woken"), p(`did.woken.${of.occasion ?? "unknown"}`)],
            [p("did.took"), took(of.seconds)],
            [p("did.models"), of.models.map((m) => <span className="cp-model" key={m.name}>{m.name}{m.served_model && m.served_model !== m.name && <span className="soft"> {p("deed.served", { model: m.served_model })}</span>} <span className="soft">{parts([pn("did.calls", m.calls), m.input_tokens === null || m.output_tokens === null ? p("did.untold") : p("did.tokens", { input: few(m.input_tokens), output: few(m.output_tokens) })])}</span></span>)],
            [p(spent?.listed ? "use.costListed" : "use.cost"), spent && <Cost of={spent} />],
            [p("did.tools"), of.tools.length ? listed(of.tools) : p("did.noTools")],
            [p("did.messages"), of.sent ? p(`did.sent.${of.sent}`) : p("deed.sentNothing")],
            [p("deed.kept"), whole && (whole.kept.claims + whole.kept.intentions ? listed([whole.kept.claims && pn("deed.claims", whole.kept.claims), whole.kept.intentions && pn("deed.intentions", whole.kept.intentions)].filter((x) => x !== 0)) : p("deed.keptNothing"))],
          ]} />
        </aside>
        {/* Where the one is below the other, what it came to is first, for its order may be long. */}
        {phone && order}
      </div>
    </>
  );
}

const DID_BY: Record<PassWhole["acts"][number]["act"], LucideIcon> = { document: FileText, social: Share2, vote: Vote, music: Music, voice: AudioLines, computer: Monitor, helper: Users, outside_tool: Plug };
/** Each thing that it did, one below the other, with how long after its beginning. */
function InOrder({ of: { began_at, calls, uses, acts, sendings } }: { of: PassWhole }) {
  const rows: { at: string; mark: LucideIcon; what: ReactNode; took?: string; ended?: ReactNode }[] = [
    ...calls.map((c) => ({ at: c.at, mark: BrainCircuit, what: <>{jobName(c.job)} <span className="soft">{c.served_model ?? c.model}</span></>, took: parts([took(c.seconds), c.input_tokens === null || c.output_tokens === null ? p("did.untold") : p("did.tokens", { input: few(c.input_tokens), output: few(c.output_tokens) })]), ended: c.outcome === "ok" ? <Is mood="ok">{p("did.outcome.done")}</Is> : <Is mood="bad">{p(`deed.call.${c.outcome}`)}</Is> })),
    ...uses.map((u) => ({ at: u.at, mark: Wrench, what: p("deed.used", { tool: u.tool }) })),
    ...acts.map((a) => ({ at: a.at, mark: DID_BY[a.act], what: p(`deed.act.${a.act}`), ended: <Is mood={a.state === "done" ? "ok" : a.state === "failed" ? "bad" : "soft"} {...(a.state === "uncertain" && { mark: CircleQuestionMark })}>{p(`did.outcome.${a.state === "uncertain" ? "unknown" : a.state}`)}</Is> })),
    ...sendings.map((s) => ({ at: s.at, mark: Send, what: s.platform ? p("deed.wroteOn", { platform: platformName(s.platform) }) : p("deed.wroteElsewhere"), ended: <Is mood={s.verdict === "arrived" ? "ok" : s.verdict === "uncertain" ? "soft" : "bad"}>{p(`did.sent.${s.verdict}`)}</Is> })),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  if (!rows.length) return <p className="soft">{p("deed.nothing")}</p>;
  return (
    <ol className="cp-order">
      {rows.map(({ at, mark: Mark, what, took: how, ended }, i) => {
        const after = (Date.parse(at) - Date.parse(began_at)) / 1_000;
        return <li key={i}><span className="small soft">{after < 0.1 ? p("deed.first") : p("deed.after", { time: took(after) })}</span><Mark className="i" aria-hidden="true" /><span>{what}</span><span className="small soft">{how}</span>{ended}</li>;
      })}
    </ol>
  );
}

/** The part of a room or a group that was changed, as its page calls it. */
const FIELD: Partial<Record<string, Word>> = { name: "rooms.set.name", purpose: "rooms.set.purpose", ambient: "rooms.set.ambient", location_disclosure: "rooms.set.where", home_room: "rooms.set.unasked", proactive: "rooms.set.unasked", voice: "rooms.set.voice", tools: "rooms.set.tools", takes_new_channels: "rooms.set.takes" };
/** Where what was changed stands today, for whoever may open that page. */
function placeOf({ change, subject }: Changed, places: Place[], pages: PageName[]): string | null {
  const may = (page: PageName, to: string) => (pages.includes(page) ? to : null);
  if (change === "setting") return may("behaviour", `/panel/behaviour/${subject}`);
  if (change === "feature") return may("behaviour", "/panel/behaviour");
  if (change === "price") return may("usage", addressOfPrice(subject));
  if (change === "version") return may("instance", "/panel/instance");
  if (change === "manager_given" || change === "manager_taken") return may("people", `/panel/people?who=${encodeURIComponent(subject)}`);
  if (change.startsWith("room_") || change.startsWith("group_")) return places.some((x) => x.id === subject) ? addressOfPlace(subject) : null;
  return may("connections", addressOfWay(subject));
}

/** Why one failed, as it is said once that is over: what to do about it stands with the connection. */
const WHY: Record<NonNullable<Changed["reason"]>, Word> = {
  turned_away: "con.why.turned_away", other_account: "con.why.other_account", left: "con.why.left", not_allowed: "con.why.not_allowed", at_host: "con.why.at_host", not_offered: "con.why.not_offered",
  no_answer: "deed.why.no_answer", waiting: "deed.why.waiting", lapsed: "deed.why.lapsed", failed: "deed.why.failed", stale_revision: "deed.why.stale_revision", not_connected: "deed.why.not_connected", no_such_attempt: "deed.why.no_such_attempt",
};

function OneChange({ id, places, pages }: { id: string; places: Place[]; pages: PageName[] }) {
  const whose = whoseChanges(places), read = useQuery(panel.change(whose, id)), kept = useKept<Changed>(["changed", whose], id), of = read.data?.payload ?? kept;
  if (!of) return <Lacks read={read} what={p("read.changed")} />;
  return <OfChange of={of} to={placeOf(of, places, pages)} known={read.error} />;
}
function OfChange({ of, to, known }: { of: Changed; to: string | null; known: unknown }) {
  const moved = useFromTo(of), why = of.reason && p(WHY[of.reason] ?? "deed.why.failed", { name: nameOfService(of.subject, of.name) });
  const [path, who] = to?.split("?who=") ?? [];
  return (
    <>
      <Head title={<ChangeLine of={of} />} lede={parts([...when(of.at), of.by ? p("did.byWho", { name: whoOf(of) }) : whoOf(of)])}><Ended row={of} /></Head>
      <ReadNotice error={known} what={p("read.changed")} />
      {why && <p className="note bad"><span>{why}</span></p>}
      <Facts all={[
        [p("deed.moved"), moved],
        [p("deed.counts"), of.change === "price" && isRates(of.after) && (of.after.since ? p("price.since", { when: clock(of.after.since) }) : p("price.always"))],
        [p("deed.field"), of.field && (FIELD[of.field] ? p(FIELD[of.field]!) : of.field)],
        [p("did.group"), of.group && (of.group.name ?? t("room.unnamed"))],
      ]} />
      {to && <p><Link to={path as never} {...(who && { search: { who: decodeURIComponent(who) } as never })} className="cp-go">{p("deed.now")}<ArrowRight className="i" aria-hidden="true" /></Link></p>}
    </>
  );
}
