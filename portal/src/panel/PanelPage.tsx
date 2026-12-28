import { Link, Navigate, useNavigate } from "@tanstack/react-router";
import { cn } from "cn";
import { Search } from "lucide-react";
import type { ReactNode } from "react";
import { buttonVariants } from "@portal/ui/button";
import { Unserved } from "../api/client";
import type { Step } from "../api/panel";
import { t } from "../i18n";
import { ManagePage } from "../manage/ManagePage";
import { Named } from "../shell/Named";
import { jump } from "../shell/Jump";
import { NoPage } from "../shell/Lost";
import { onPhone } from "../shell/phone";
import { useOwnName } from "../shell/tab";
import { Waiting } from "../shell/states";
import { Vitals } from "../status/StatusPage";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { AuditLog } from "./AuditLog";
import { EntryPage } from "./Entry";
import { AddPage } from "./AddRoom";
import { Behaviour } from "./Behaviour";
import { Connection } from "./Connection";
import { Connections } from "./Connections";
import { Health } from "./Health";
import { Instance } from "./Instance";
import type { PageName } from "./names";
import { Overview } from "./Overview";
import { addressOf, calledOf, onIt, usePages } from "./pages";
import { Head } from "./parts";
import { RoomPage } from "./Room";
import { SetUp } from "./SetUp";
import { PricePage } from "./Price";
import { Reached } from "./Reached";
import { UsagePage } from "./Usage";
import { useView } from "./view";
import { p } from "./words";
import "./panel.css";

/** One page of the control panel (docs/design/web/control-panel.md). `page` is undefined for an address that has none. One that is not for whoever asks is told no other way. */
export default function PanelPage(of: Shown) { return <><Reached /><Page {...of} /></>; }
type Shown = { page: PageName | undefined; item?: string | undefined };
function Page({ page, item }: Shown) {
  const { managed, places, told, setup, steps, holds, pages } = usePages(), of = calledOf(places);
  const [{ group }, show] = useView(), phone = onPhone.use(), within = { group, onGroup: (to: string) => show({ group: to, platform: undefined }) };
  const go = useNavigate();
  /** One person has one address, and so has the list of them, which keeps what it was narrowed to. */
  const toPeople = (who: string | null, search: { group?: string } = {}) => void go({ to: (who ? `${addressOf("people")}/${encodeURIComponent(who)}` : addressOf("people")) as never, search: search as never, replace: true, viewTransition: false, resetScroll: false });
  if (page === undefined) return <NoPage />;
  if (!pages) return <Area of={of}><Waiting what={p("panel")} like="page" /></Area>;
  if (managed.isSuccess && !places.length) return <Area name={page} of={of}><Nobody /></Area>;
  // What they look after cannot be read, and with it which pages are theirs.
  if (!pages.length) return <Area name={page} of={of}><Head title={p(`page.${page}`)} /><Held read={managed} what={t("read.managed")}>{() => null}</Held></Area>;
  // It is there also once no step is left, so that how it ended can be read.
  if (page === "set-up" && holds) return <Steps read={steps} of={of}>{(items) => <SetUp steps={items} item={item} told={told} pages={pages} places={places} />}</Steps>;
  if (!pages.includes(page)) return page === "overview" ? <Navigate to={addressOf(pages[0]!) as never} replace viewTransition={false} /> : <NoPage />;
  const draws: Record<Exclude<PageName, "set-up">, () => ReactNode> = {
    overview: () => <Overview places={places} told={told} pages={pages} steps={steps} />,
    people: () => <ManagePage key="people" view="people" group={group} onGroup={(to) => toPeople(null, { group: to })} who={item} onWho={(to) => toPeople(to)} />, rooms: () => (item === "new" || item === "new-group" ? <AddPage key={item} what={item} on={setup && setup.connections.filter((c) => c.state !== "off").map((c) => c.id)} /> : item ? <RoomPage id={item} /> : <ManagePage key="rooms" view="rooms" {...within} />),
    connections: () => (item ? <Connection told={told} id={item} /> : <Connections told={told} />), behaviour: () => <Behaviour told={told} item={item} may={onIt(places, "manage_settings")} accounts={pages.includes("connections")} />, "audit-log": () => (item ? <EntryPage item={item} places={places} pages={pages} /> : <AuditLog places={places} pages={pages} />), usage: () => (item ? <PricePage model={item} /> : <UsagePage />),
    health: () => (phone ? <Health /> : <Vitals title={p("page.health")} />), instance: () => <Instance told={told} places={places} aside={(steps.data?.payload?.items ?? []).filter((x) => x.state === "aside")} />,
  };
  return <Area name={page} of={of} one={!!item}>{draws[page as Exclude<PageName, "set-up">]()}</Area>;
}

/** All of the width, under the page's own name in the browser's tab. `of`: which instance it is about, where the menu has no room to say it. */
function Area({ name, of, one = false, children }: { name?: PageName; of: string; /** Whether it is one thing of the page and not the page. */ one?: boolean; children: ReactNode }) {
  useOwnName(name && p(`page.${name}`));
  return <div className="in wide cp" data-page={name} data-one={one || undefined}><div className="cp-of"><Named name={of} /><button className="ib seeks" onClick={() => jump.set(true)} aria-label={p("reach.label")}><Search className="i" aria-hidden="true" /></button></div>{children}</div>;
}

function Nobody() {
  return (
    <>
      <Head title={p("panel")} />
      <p className="soft">{p("nothing")}</p>
      <p><Link to="/you" data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{t("manage.toYou")}</Link></p>
    </>
  );
}

/** Its page is not in the menu while no step is known to be left, but whoever has its address is told how it ended, or that it can't be told. */
function Steps({ read, of, children }: { read: ReturnType<typeof usePages>["steps"]; of: string; children: (steps: Step[]) => ReactNode }) {
  if (!read.isFetched) return <Area name="set-up" of={of}><Waiting what={p("page.set-up")} like="page" /></Area>;
  if (read.data?.payload?.items.length) return <Area name="set-up" of={of}>{children(read.data.payload.items)}</Area>;
  return read.error && !(read.error instanceof Unserved) ? <Area name="set-up" of={of}><Head title={p("page.set-up")} lede={p("lede.set-up")} /><ReadNotice error={read.error} what={p("read.steps")} /></Area> : <NoPage />;
}
