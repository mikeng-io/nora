import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { Place } from "../api/managed";
import { panel, type Step } from "../api/panel";
import { listed } from "../i18n";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { ChangeLine, whoOf } from "./Activity";
import { useConnections } from "./connected";
import { nameOfWay } from "./Connections";
import type { PageName } from "./names";
import { addressOf, instanceOf, type useSetup } from "./pages";
import { Cost, counted, few, Head, needs, Sheet, Stands, tokensOf } from "./parts";
import { jobName } from "./Usage";
import { p, pn } from "./words";

type Setup = ReturnType<typeof useSetup>["setup"];
/** Whether anything needs the one who looks, and the newest of each page that is theirs. */
export function Overview({ places, setup, pages, steps }: { places: Place[]; setup: Setup; pages: PageName[]; steps: Step[] }) {
  const has = (page: PageName) => pages.includes(page), there = places.filter((x) => !x.retired), groups = pn("overview.groups", there.filter((x) => x.kind === "unit").length), rooms = pn("overview.rooms", there.filter((x) => x.kind === "room").length);
  return (
    <>
      <Head title={p("page.overview")} lede={setup?.started_at ? p("overview.runs", { groups, rooms, when: clock(setup.started_at) }) : p("overview.holds", { groups, rooms })} />
      <Needed connections={has("connections")} setup={setup} steps={steps} />
      <div className="cp-cols">
        {has("connections") && <Ways setup={setup} />}
        {has("usage") && <Today />}
        {has("activity") && <Lately called={instanceOf(places)?.name ?? "Nora"} />}
      </div>
    </>
  );
}

/** What somebody has to do, or that there is nothing. */
function Needed({ connections, setup, steps }: { connections: boolean; setup: Setup; steps: Step[] }) {
  const read = useConnections(setup), out = connections ? read.items.filter((c) => needs(c.state)) : [], left = steps.filter((s) => s.state === "open");
  if (connections && read.isPending) return null;
  if (!out.length && !left.length) return connections && read.error && !read.items.length ? <p className="note" role="status">{p("overview.unread")}</p> : connections && <p className="cp-well"><Check className="i" aria-hidden="true" />{p("overview.well")}</p>;
  return (
    <ul className="cp-needs">
      {out.map((c) => <Need key={c.id} page="connections" to={p("overview.toConnections")} says={c.state === "needs_you" && c.kind === "chat" ? p("ways.out") : undefined}>{p("overview.needs", { name: nameOfWay(c) })}</Need>)}
      {left.length > 0 && <Need page="set-up" to={p("overview.toSetUp")} quiet>{p("overview.missing", { steps: listed(left.map((s) => p(`step.${s.id}`))) })}</Need>}
    </ul>
  );
}
const Need = ({ page, to, says, quiet = false, children }: { page: PageName; to: string; says?: string | undefined; quiet?: boolean; children: ReactNode }) => (
  <li data-quiet={quiet || undefined}>
    {!quiet && <TriangleAlert className="i" aria-hidden="true" />}
    <span><b>{children}</b>{says && <span className="small">{says}</span>}</span>
    <Link to={addressOf(page) as never} className="cp-go">{to}<ArrowRight className="i" aria-hidden="true" /></Link>
  </li>
);

const Part = ({ title, page, children }: { title: string; page: PageName; children: ReactNode }) => (
  <section>
    <header><h2>{title}</h2><Link to={addressOf(page) as never} className="cp-go" aria-label={`${p("overview.all")}: ${p(`page.${page}`)}`}>{p("overview.all")}<ArrowRight className="i" aria-hidden="true" /></Link></header>
    {children}
  </section>
);

function Ways({ setup }: { setup: Setup }) {
  const read = useConnections(setup), chats = read.items.filter((c) => c.kind === "chat" && c.state !== "not_set_up");
  return (
    <Part title={p("page.connections")} page="connections">
      <Held read={read} what={p("read.connections")} many={4}>{() => (
        <Sheet few label={p("page.connections")} columns={[{ name: p("ways.service") }, { name: p("ways.state") }, { name: p("ways.wrote"), number: true }]}
          rows={chats.map((c) => ({ id: c.id, cells: [nameOfWay(c), <Stands state={c.state} />, c.last_written_at && <span className="soft">{age(c.last_written_at)}</span>] }))} />
      )}</Held>
    </Part>
  );
}

function Today() {
  const read = useQuery(panel.usage("job", "today"));
  return (
    <Part title={p("overview.today")} page="usage">
      <Held read={read} what={p("read.usage")} many={4} none={p("use.none")}>{({ items, total }) => (
        <Sheet label={p("overview.today")} columns={[{ name: p("use.split.job") }, { name: p("use.calls"), number: true }, { name: p("use.tokens"), number: true }, { name: p("use.cost"), number: true }]}
          rows={[...items.map((i) => ({ id: i.id, cells: [jobName(i.id), counted(i.calls), tokensOf(i) === null ? <span className="soft">{p("use.unknown")}</span> : few(tokensOf(i)!), <Cost of={i} />] })), { id: "all", cells: [<b>{p("use.all")}</b>, counted(total.calls), few(tokensOf(total) ?? 0), <Cost of={total} />] }]} />
      )}</Held>
    </Part>
  );
}

/** How many of the last changes stand here. */
const LAST = 6;
function Lately({ called }: { called: string }) {
  const read = useInfiniteQuery(panel.changed({})), all = read.data?.pages[0]?.payload?.items ?? [];
  return (
    <Part title={p("overview.changes")} page="activity">
      <ReadNotice error={read.error} what={p("read.changed")} />
      <ul className="cp-lately">
        {all.slice(0, LAST).map((c) => <li key={c.id}><span className="soft">{clock(c.at)}</span><span><ChangeLine of={c} called={called} /></span><span className="small soft">{whoOf(c)}</span></li>)}
      </ul>
    </Part>
  );
}
