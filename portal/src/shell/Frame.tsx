import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CatchBoundary, Link, Navigate, Outlet, useRouterState } from "@tanstack/react-router";
import { FileText, MessageCircle, Search, Settings, SlidersHorizontal, UserRound, UsersRound, WifiOff } from "lucide-react";
import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { Unavailable } from "../api/client";
import { demo } from "../api/demo";
import { q } from "../api/queries";
import { NowMap } from "../circle/Now";
import { useSignalRead } from "../circle/signal";
import { talk } from "../conversation/state";
import { t, type MessageKey } from "../i18n";
import { clock } from "../time";
import { unitsOf } from "../threads/data";
import { Spool } from "./icons";
import { Jump, jump } from "./Jump";
import { Broken } from "./Lost";
import { followOthers, recall, turn } from "./session";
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

/** The page comes first; the conversation and what draws its cards follow. */
const Conversation = lazy(() => import("../conversation/Conversation"));

export function Frame() {
  const signedIn = demo.signedIn.use();
  const client = useQueryClient();
  const person = turn.use();
  useEffect(() => followOthers(client), [client]);
  return signedIn ? <Inside key={person} /> : <Navigate to="/sign-in" />;
}

function Inside() {
  useLiveChanges();
  useSignalRead();
  const { isPaused, error } = useQuery(q.me);
  useEffect(() => { if (isPaused || error instanceof Unavailable) recall(); }, [isPaused, error]);
  const offline = useOffline();
  const open = talk.open.use();
  const wide = useMedia(WIDE);
  // Where the conversation covers the page, following a link out of it shows the page.
  const href = useRouterState({ select: (s) => s.location.href });
  useEffect(() => {
    if (!matchMedia(WIDE).matches) talk.open.set(false);
  }, [href]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && !matchMedia(WIDE).matches && talk.open.set(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, []);

  // Over the page the conversation takes the focus, and gives it back when it closes.
  const sheet = open && !wide;
  const convo = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!sheet) return;
    const was = document.activeElement as HTMLElement | null;
    convo.current?.focus();
    return () => was?.focus();
  }, [sheet]);

  const cls = ["frame", open ? (wide ? "" : "sheet") : "solo", offline ? "offline" : ""].filter(Boolean).join(" ");
  return (
    <div className={cls}>
      <Rail inert={sheet} />
      <main className="main" inert={sheet}>
        <div className="off" role="status">
          <span>
            <WifiOff className="i" aria-hidden="true" />
            {offline && t("frame.offline")}
          </span>
        </div>
        {wide && !open && (
          <button className="b talk" onClick={() => talk.open.set(true)}>
            <MessageCircle className="i" aria-hidden="true" />
            Nora
          </button>
        )}
        <Suspense><Outlet /></Suspense>
      </main>
      <div className="scrim" onClick={() => talk.open.set(false)} />
      <aside className="convo" ref={convo} tabIndex={-1} role={sheet ? "dialog" : undefined} aria-modal={sheet || undefined} aria-label={t("talk.label")}>
        <CatchBoundary getResetKey={() => "talk"} errorComponent={Broken}>
          <Suspense><Conversation onClose={() => talk.open.set(false)} /></Suspense>
        </CatchBoundary>
      </aside>
      <Jump />
    </div>
  );
}

function Rail({ inert }: { inert: boolean }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const me = useQuery(q.me);
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const wide = useMedia(WIDE);
  const mayManage = me.data?.payload?.may_manage ?? false;
  return (
    <nav className="rail" inert={inert} aria-label={t("nav.label")}>
      <div className="mark">
        <img src={emblem} alt="" />
        <span>NORA</span>
      </div>
      {units[0] && <div className="unit" title={t("nav.group")}>{units[0].rooms.join(" · ")}</div>}
      <button className="find" onClick={() => jump.set(true)}>
        <Search className="i" aria-hidden="true" />
        <span className="l">{t("jump.open")}</span>
        <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K"}</kbd>
      </button>
      {PLACES.filter((p) => p.to !== "/manage" || mayManage).map((p) => {
        const here = path === p.to || p.under.some((u) => path.startsWith(u));
        return (
          <Link key={p.to} to={p.to} className={p.to === "/manage" ? "nav manage" : "nav"} aria-current={here ? "page" : undefined} viewTransition>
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
        <span className="soft">{s && (s.next_step_at ? t("nora.nextAt", { time: clock(s.next_step_at) }) : t("nora.nothingNext"))}</span>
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
