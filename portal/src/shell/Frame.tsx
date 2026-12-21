import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, Outlet, useRouterState } from "@tanstack/react-router";
import { FileText, MessageCircle, Search, Settings, SlidersHorizontal, UserRound, UsersRound, WifiOff } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { demo } from "../api/demo";
import { q } from "../api/queries";
import { NowMap } from "../circle/Now";
import { Conversation } from "../conversation/Conversation";
import { talk } from "../conversation/state";
import { writtenBy } from "../conversation/unsent";
import { t, type MessageKey } from "../i18n";
import { clock } from "../time";
import { unitsOf } from "../threads/data";
import { Spool } from "./icons";
import { Jump, jump } from "./Jump";
import { useLiveChanges } from "./live";
import { useOffline } from "./online";
import { Avatar } from "./people";
import { setTheme, theme, type Theme } from "./theme";

type Place = { to: "/" | "/circle" | "/documents" | "/you" | "/manage"; label: MessageKey; icon: ReactNode; under: string[] };

const icon = (I: typeof UsersRound) => <I className="i" aria-hidden="true" />;
const PLACES: Place[] = [
  { to: "/", label: "nav.threads", icon: <Spool />, under: ["/threads/"] },
  { to: "/circle", label: "nav.circle", icon: icon(UsersRound), under: ["/people/", "/rooms/"] },
  { to: "/documents", label: "nav.documents", icon: icon(FileText), under: ["/documents/", "/files"] },
  { to: "/you", label: "nav.you", icon: icon(UserRound), under: [] },
  { to: "/manage", label: "nav.manage", icon: icon(SlidersHorizontal), under: [] },
];

const WIDE = "(min-width: 1100px)";

function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const m = matchMedia(query);
    const on = () => setMatches(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, [query]);
  return matches;
}

export function Frame() {
  useLiveChanges();
  const signedIn = demo.signedIn.use();
  const offline = useOffline();
  const client = useQueryClient();
  const person = useQuery(q.me).data?.payload?.person.id ?? null;
  const open = talk.open.use();
  const wide = useMedia(WIDE);
  useEffect(() => {
    if (!matchMedia(WIDE).matches) talk.open.set(false);
  }, []);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !matchMedia(WIDE).matches && talk.open.set(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, []);

  // Another person's page never shows what this one held, and never sends what this one wrote.
  useEffect(() => {
    writtenBy(signedIn ? person : null);
    if (!signedIn) client.clear();
  }, [signedIn, person, client]);

  if (!signedIn) return <Navigate to="/sign-in" />;

  const cls = ["frame", open ? (wide ? "" : "sheet") : "solo", offline ? "offline" : ""].filter(Boolean).join(" ");
  return (
    <div className={cls}>
      <Rail />
      <main className="main">
        <div className="off" role="status">
          <span>
            <WifiOff className="i" aria-hidden="true" />
            {offline && t("frame.offline")}
          </span>
        </div>
        {wide && !open && (
          <button className="b" style={{ position: "fixed", right: 24, top: 20, zIndex: 5, background: "var(--raised)" }} onClick={() => talk.open.set(true)}>
            <MessageCircle className="i" aria-hidden="true" />
            Nora
          </button>
        )}
        <Outlet />
      </main>
      <div className="scrim" onClick={() => talk.open.set(false)} />
      <aside className="convo" aria-label={t("talk.label")}>
        <Conversation onClose={() => talk.open.set(false)} />
      </aside>
      <Jump />
    </div>
  );
}

function Rail() {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const me = useQuery(q.me);
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const wide = useMedia(WIDE);
  const mayManage = me.data?.payload?.may_manage ?? false;
  return (
    <nav className="rail" aria-label={t("nav.label")}>
      <div className="mark">
        <img src={emblem} alt="" />
        <span>NORA</span>
      </div>
      {units[0] && (
        <div className="unitw">
          <div className="unit" title={t("nav.group")}>
            <span>{units[0].rooms.join(" · ")}</span>
          </div>
        </div>
      )}
      <button className="find" onClick={() => jump.set(true)}>
        <Search className="i" aria-hidden="true" />
        <span className="l">{t("jump.open")}</span>
        <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K"}</kbd>
      </button>
      {PLACES.filter((p) => p.to !== "/manage" || mayManage).map((p) => {
        const here = path === p.to || p.under.some((u) => path.startsWith(u));
        return (
          <Link key={p.to} to={p.to} className="nav" aria-current={here ? "page" : undefined} viewTransition>
            {p.icon}
            <span className="l">{t(p.label)}</span>
          </Link>
        );
      })}
      <button className="nav nora" onClick={() => talk.open.set(!talk.open.get())}>
        <img className="nv" src={emblem} alt="" />
        <span className="l">Nora</span>
        <span className="sr">{t("talk.open")}</span>
      </button>
      {wide && <NowMap map={path !== "/circle"} />}
      <NoraStatus />
      <div className="grow" />
      <ThemeSwitch />
      <Link to="/settings" className="nav settings" aria-current={path === "/settings" ? "page" : undefined} viewTransition>
        <Settings className="i" aria-hidden="true" />
        <span className="l">{t("nav.settings")}</span>
      </Link>
      {me.data?.payload && (
        <Link to="/you" className="me">
          <Avatar person={me.data.payload.person} />
          <span>{me.data.payload.person.name}</span>
        </Link>
      )}
    </nav>
  );
}

function NoraStatus() {
  const nora = useQuery(q.nora);
  const s = nora.data?.payload;
  return (
    <Link to="/nora" className="nstat">
      <img src={emblem} alt="" />
      <div>
        <b>{s ? t(`nora.state.${s.state}`) : t("nora.state.unknown")}</b>
        <span className="soft">{s?.next_step_at ? t("nora.nextAt", { time: clock(s.next_step_at) }) : t("nora.nothingNext")}</span>
      </div>
    </Link>
  );
}

function ThemeSwitch() {
  const current = theme.use();
  const options: Theme[] = ["auto", "light", "dark"];
  return (
    <div className="seg" role="group" aria-label={t("settings.theme")}>
      {options.map((o) => (
        <button key={o} aria-pressed={current === o} onClick={() => setTheme(o)}>{t(`settings.theme.${o}`)}</button>
      ))}
    </div>
  );
}

export { ThemeSwitch };
