import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { Place } from "../api/managed";
import { panel } from "../api/panel";
import { listed, t } from "../i18n";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { ChangeLine, whoOf } from "./Activity";
import { useConnections } from "./connected";
import { nameOfWay } from "./Connections";
import type { PageName } from "./names";
import { addressOf, calledOf, type usePages, type useSetup } from "./pages";
import { Cost, counted, Head, needs, Sheet, Stands, Tokens, well } from "./parts";
import { jobName } from "./Usage";
import { p, pn } from "./words";

type Told = ReturnType<typeof useSetup>;
type Steps = ReturnType<typeof usePages>["steps"];
/** Whether anything needs the one who looks, and the newest of each page that is theirs. */
export function Overview({ places, told, pages, steps }: { places: Place[]; told: Told; pages: PageName[]; steps: Steps }) {
  const { setup } = told;
  const has = (page: PageName) => pages.includes(page), there = places.filter((x) => !x.retired), groups = pn("overview.groups", there.filter((x) => x.kind === "unit").length), rooms = pn("overview.rooms", there.filter((x) => x.kind === "room").length);
  return (
    <>
      <Head title={p("page.overview")} lede={setup?.started_at ? p("overview.runs", { groups, rooms, when: clock(setup.started_at) }) : p("overview.holds", { groups, rooms })} />
      <Needed connections={has("connections")} told={told} steps={steps} />
      {!setup && !has("connections") && <ReadNotice error={told.error} what={t("read.setup")} />}
      <div className="cp-cols">
        {has("connections") && <Ways told={told} />}
        {has("usage") && <Today />}
        {has("activity") && <Lately called={calledOf(places)} />}
      </div>
    </>
  );
}

/** What somebody has to do and what is not as it should be, or that there is nothing. That is said only once all of it was read. */
function Needed({ connections, told, steps }: { connections: boolean; told: Told; steps: Steps }) {
  const read = useConnections(told, connections), out = read.items.filter((c) => !well(c.state)), left = steps.data?.payload?.items.filter((s) => s.state === "open") ?? [];
  if ((connections && read.isPending) || !steps.isFetched) return null;
  const unread = connections && !!read.error && !read.items.length;
  return (
    <>
      {(out.length > 0 || left.length > 0) && <ul className="cp-needs">
        {out.map((c) => <Need key={c.id} page="connections" to={p("overview.toConnections")} quiet={c.state === "connecting"} says={c.state === "needs_you" && c.kind === "chat" ? p("ways.out") : undefined}>{p(needs(c.state) ? "overview.needs" : `overview.${c.state as "not_working"}`, { name: nameOfWay(c) })}</Need>)}
        {left.length > 0 && <Need page="set-up" to={p("overview.toSetUp")} quiet>{p("overview.missing", { steps: listed(left.map((s) => p(`step.${s.id}`))) })}</Need>}
      </ul>}
      {unread && <p className="note" role="status">{p("overview.unread")}</p>}
      {connections && !unread && !out.length && !left.length && <p className="cp-well"><Check className="i" aria-hidden="true" />{p(steps.data ? "overview.well" : "overview.reached")}</p>}
      <ReadNotice error={steps.error} what={p("read.steps")} />
    </>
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

function Ways({ told }: { told: Told }) {
  const read = useConnections(told), chats = read.items.filter((c) => c.kind === "chat" && c.state !== "not_set_up");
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
          rows={[...items.map((i) => ({ id: i.id, cells: [jobName(i.id), counted(i.calls), <Tokens of={i} />, <Cost of={i} />] })), { id: "all", cells: [<b>{p("use.all")}</b>, counted(total.calls), <Tokens of={total} />, <Cost of={total} />] }]} />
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
