import { Link } from "@tanstack/react-router";
import { ArrowLeft } from "lucide-react";
import emblem from "../../../assets/nora-emblem.svg";
import { talk } from "../conversation/state";
import { Wrote } from "../conversation/Wrote";
import { t } from "../i18n";
import { Find } from "../shell/Jump";
import { Named } from "../shell/Named";
import { useOthers } from "../shell/others";
import { agentIcon, AppName, openApp, PhoneMenu } from "../shell/Places";
import { ThemeSwitch } from "../shell/Schemes";
import { Lamp } from "../status/Lamp";
import { Bar } from "./Bar";
import { PanelLink, panelLink } from "./link";
import { PAGES, type PageName } from "./names";
import { addressOf, calledOf, ICONS, usePages } from "./pages";
import { p } from "./words";
import "./panel.css";

/** The pages in the parts people look for them in: who is there, how she works, what she did, and what she runs on. */
const GROUPS: PageName[][] = [["overview"], ["people", "rooms"], ["connections", "behaviour"], ["audit-log", "usage", "health"], ["instance", "set-up"]];

/** What has an address in one of these is opened on the page itself, and leaves it by being closed. */
const ON_PAGE: PageName[] = ["behaviour", "set-up"];

/** The control panel's own menu, in place of the portal's. It names only the pages that are there for whoever looks, and the instance it is about. */
export default function PanelMenu({ path, phone }: { path: string; phone: boolean }) {
  const { places, pages } = usePages(), others = useOthers(), name = calledOf(places), at = path.replace(/\/$/, ""), here = (page: PageName) => at === addressOf(page) || (page !== "overview" && at.startsWith(`${addressOf(page)}/`)) || /* A price is of Usage. */ (page === "usage" && at.startsWith("/panel/prices/"));
  const back = <ArrowLeft className="i" aria-hidden="true" />, mark = (page: PageName) => page === "health" && <Lamp />;
  if (phone) {
    const open = PAGES.find(here);
    return (
      <Bar page={open} name={name} inside={!!open && at !== addressOf(open) && !ON_PAGE.includes(open)}>
        <PhoneMenu label={p("menu")} rows={[
          { to: "/", name: p("back"), icon: back }, ...(pages ?? []).map((page) => ({ to: addressOf(page), name: <>{p(`page.${page}`)}{mark(page)}</>, icon: ICONS[page], here: here(page) })),
          ...others.map(({ name, url }) => ({ name: <AppName name={name} />, icon: agentIcon, does: () => openApp(url) })),
        ]} />
      </Bar>
    );
  }
  return (
    <>
      <div className="mark cp-mark"><img src={emblem} alt="" /><span><Named name={name}><small>{p("panel")}</small></Named></span></div>
      <Link to="/" className="nav cp-back" viewTransition>{back}<span className="l">{p("back")}</span></Link>
      <Find />
      <nav className="cp-menu" aria-label={p("menu")}>
        {GROUPS.map((group) => group.filter((page) => pages?.includes(page))).filter((group) => group.length).map((group) => (
          <div key={group[0]}>
            {group.map((page) => <PanelLink key={page} to={panelLink(page)} className="nav" activeOptions={{ exact: true }} aria-current={here(page) ? "page" : undefined} viewTransition>{ICONS[page]}<span className="l">{p(`page.${page}`)}</span>{mark(page)}</PanelLink>)}
          </div>
        ))}
      </nav>
      <button className="nav nora" onClick={() => talk.open.set(!talk.open.get())}><img className="nv" src={emblem} alt="" /><span className="l">Nora</span><span className="sr">{t("talk.open")}</span><Wrote /></button>
      <div className="grow" />
      <div className="schemes"><ThemeSwitch /></div>
    </>
  );
}
