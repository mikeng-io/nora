import { Link, Navigate } from "@tanstack/react-router";
import { cn } from "cn";
import type { ReactNode } from "react";
import { buttonVariants } from "@portal/ui/button";
import { t } from "../i18n";
import { ManagePage } from "../manage/ManagePage";
import { NoPage } from "../shell/Lost";
import { useOwnName } from "../shell/tab";
import { Waiting } from "../shell/states";
import { Vitals } from "../status/StatusPage";
import { Held } from "../threads/ReadNotice";
import { ActivityPage } from "./Activity";
import { Behaviour } from "./Behaviour";
import { Connections } from "./Connections";
import { Instance } from "./Instance";
import type { PageName } from "./names";
import { Overview } from "./Overview";
import { addressOf, usePages, useSetup } from "./pages";
import { Head } from "./parts";
import { SetUp } from "./SetUp";
import { UsagePage } from "./Usage";
import { p } from "./words";
import "./panel.css";

/** One page of the control panel (docs/design/web/control-panel.md). `page` is undefined for an address that has none. One that is not for whoever asks is told no other way. */
export default function PanelPage({ page }: { page: PageName | undefined }) {
  const all = usePages(), { managed, places, setup, steps, pages } = all;
  if (page === undefined) return <NoPage />;
  if (!pages) return <Area><Waiting what={p("panel")} like="page" /></Area>;
  if (managed.isSuccess && !places.length) return <Area name={page}><Nobody /></Area>;
  // What they look after cannot be read, and with it which pages are theirs.
  if (!pages.length) return <Area name={page}><Head title={p(`page.${page}`)} /><Held read={managed} what={t("read.managed")}>{() => null}</Held></Area>;
  if (!pages.includes(page)) return page === "overview" ? <Navigate to={addressOf(pages[0]!) as never} replace viewTransition={false} /> : page === "set-up" ? <Finished may={pages.includes("overview")} all={all} /> : <NoPage />;
  const draws: Record<PageName, () => ReactNode> = {
    overview: () => <Overview places={places} setup={setup} pages={pages} steps={steps} />,
    people: () => <ManagePage key="people" view="people" />, rooms: () => <ManagePage key="rooms" view="rooms" />,
    connections: () => <Connections setup={setup} />, behaviour: () => <Behaviour setup={setup} />, activity: () => <ActivityPage places={places} />, usage: () => <UsagePage />,
    health: () => <Vitals title={p("page.health")} />, instance: () => <Runs places={places} />, "set-up": () => <SetUp steps={steps} />,
  };
  return <Area name={page}>{draws[page]()}</Area>;
}

/** All of the width, under the page's own name in the browser's tab. */
function Area({ name, children }: { name?: PageName; children: ReactNode }) {
  useOwnName(name && p(`page.${name}`));
  return <div className="in wide cp" data-page={name}>{children}</div>;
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

/** Its page is not in the menu once no step is left, but whoever still has its address is told how it ended. */
function Finished({ may, all: { steps } }: { may: boolean; all: ReturnType<typeof usePages> }) {
  return may && steps.length ? <Area name="set-up"><SetUp steps={steps} /></Area> : <NoPage />;
}

const Runs = ({ places }: { places: Parameters<typeof useSetup>[0] }) => {
  const read = useSetup(places);
  return read.setup ? <Instance setup={read.setup} /> : <><Head title={p("page.instance")} lede={p("lede.instance")} /><Held read={read} what={t("read.setup")} many={4}>{() => null}</Held></>;
};
