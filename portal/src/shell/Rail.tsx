import { CatchBoundary, Link, useRouterState } from "@tanstack/react-router";
import { Settings } from "lucide-react";
import { lazy, Suspense } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { useApps } from "../apps/apps";
import { NowMap } from "../circle/Now";
import { talk, WIDE } from "../conversation/state";
import { Wrote } from "../conversation/Wrote";
import { t } from "../i18n";
import { SoundKey, SoundMark } from "../music/Sounding";
import { Lamp } from "../status/Lamp";
import { useHer } from "../thread/her";
import { Rosette } from "../thread/Rosette";
import { useUnits } from "../threads/data";
import { group, pick } from "../threads/group";
import { calm } from "./calm";
import { Glaze } from "./Glaze";
import { Find } from "./Jump";
import { useOthers } from "./others";
import { Avatar } from "./people";
import { onPhone, shaped } from "./phone";
import { appIcon, AppName, APPS_AFTER, isAt, Places, usePlaces } from "./Places";
import { useManageNamed, useMe } from "./session";
import { Waiting } from "./states";

/** Whether the menu stands beside the page with its words. */
export const onWide = shaped(WIDE);
export const isPanel = (path: string) => /^\/panel(\/|$)/.test(path);

/** The menu's choice of light or dark comes by itself, for what draws it is large and a phone's menu has none. */
const ThemeSwitch = lazy(() => import("./Schemes").then((m) => ({ default: m.ThemeSwitch })));
/** The control panel has a menu of its own, which comes with it: few people ever open it. */
const PanelMenu = lazy(() => import("../panel/Menu"));
/** What the name opens where other agents run here. It comes by itself, for hardly anybody is told of one. */
const Named = lazy(() => import("./Named").then((m) => ({ default: m.Named })));
const BRAND = "NORA";

export function Rail({ inert }: { inert: boolean }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const me = useMe();
  const { units } = useUnits(), unit = pick(units, null, group.use());
  const wide = onWide.use(), rest = calm.use();
  const mayManage = useManageNamed(), places = usePlaces(mayManage), apps = useApps(), others = useOthers();
  const phone = onPhone.use();
  if (isPanel(path)) {
    const menu = <Suspense><PanelMenu path={path} phone={phone} /></Suspense>;
    return phone ? <div role="navigation" className="rail" inert={inert} aria-label={t("nav.label")}>{menu}</div> : <Glaze role="navigation" className="rail" inert={inert} aria-label={t("nav.label")}>{menu}</Glaze>;
  }
  if (phone) return <div className="rail" inert={inert}><Places path={path} manages={mayManage} /></div>;
  return (
    <Glaze role="navigation" className="rail" inert={inert} aria-label={t("nav.label")}>
      <div className="mark">
        <img src={emblem} alt="" />
        <span>{others.length ? <CatchBoundary getResetKey={() => "named"} errorComponent={() => <>{BRAND}</>}><Suspense fallback={BRAND}><Named name={BRAND} /></Suspense></CatchBoundary> : BRAND}</span>
      </div>
      {units.length > 1 && unit?.name && <div className="unit" title={t("nav.group")}>{unit.name}</div>}
      <Find />
      {places.flatMap((p) => {
        const here = isAt(p, path);
        const entry = (
          <Link key={p.to} to={p.to} className="nav" aria-current={here ? "page" : undefined} viewTransition>
            {p.icon}
            <span className="l">{t(p.label)}</span>
            {p.to === "/health" && <Lamp />}
            {p.to === "/music" && <SoundMark />}
          </Link>
        );
        // A key cannot stand inside a link. On the page itself there are keys already.
        const shown = p.to === "/music" && wide ? <div key={p.to} className="nav-music">{entry}{!here && <SoundKey />}</div> : entry;
        return p.to === APPS_AFTER ? [shown, ...apps.map(({ name, url }) => <a key={url} className="nav" href={url} target="_blank" rel="noopener">{appIcon}<span className="l"><AppName name={name} /></span></a>)] : [shown];
      })}
      <button className="nav nora" onClick={() => talk.open.set(!talk.open.get())}>
        <img className="nv" src={emblem} alt="" />
        <span className="l">Nora</span>
        <span className="sr">{t("talk.open")}</span>
        <Wrote />
      </button>
      {wide && path !== "/circle" && rest && <NowMap />}
      <NoraStatus />
      <div className="grow" />
      {/* It has its height before the choice is there, and keeps it, empty, where its code did not arrive. */}
      <div className="schemes">
        <CatchBoundary getResetKey={() => "schemes"} errorComponent={() => null}>
          <Suspense><ThemeSwitch /></Suspense>
        </CatchBoundary>
      </div>
      <Link to="/settings" className="nav settings" aria-current={path === "/settings" ? "page" : undefined} viewTransition>
        <Settings className="i" aria-hidden="true" />
        <span className="l">{t("nav.settings")}</span>
      </Link>
      {me && (
        <Link to="/you" className="me">
          <Avatar person={me.person} />
          <span>{me.person.name}</span>
        </Link>
      )}
    </Glaze>
  );
}

export function NoraStatus() {
  const { state } = useHer();
  return (
    <Link to="/nora" className="nstat">
      <Rosette size={40} />
      <div>
        <b>Nora</b>
        {state ? <span className="soft swap" key={state}>{t(`nora.state.${state}`)}</span> : <Waiting what={t("read.nora")} like="words" many={1} />}
      </div>
    </Link>
  );
}
