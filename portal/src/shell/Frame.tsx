import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { CatchBoundary, Link, Navigate, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";
import { FileText, Menu as MenuIcon, MessageCircle, Music2, Search, Settings, SlidersHorizontal, UserRound, UsersRound, WifiOff } from "lucide-react";
import { Button, Menu, SegmentedControl } from "glisse";
import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode, type TouchEvent } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { newCache } from "../api/cache";
import { SignedOut } from "../api/client";
import { q } from "../api/queries";
import { NowMap } from "../circle/Now";
import { useSignalRead } from "../circle/signal";
import { talk } from "../conversation/state";
import { useSpeaker } from "../music/useSpeaker";
import { language, t, type MessageKey } from "../i18n";
import { Glaze } from "./Glaze";
import { clock } from "../time";
import { unitsOf } from "../threads/data";
import { Arches, Spool } from "./icons";
import { Jump, jump } from "./Jump";
import { Broken } from "./Lost";
import { doubt, onOthers, present, recall, session, useMe } from "./session";
import { useLiveChanges } from "./live";
import { useOffline } from "./online";
import { Avatar, useLooks } from "./people";
import { setTheme, theme, type Theme } from "./theme";
import { Rosette } from "../thread/Rosette";

type Place = { to: "/" | "/circle" | "/graph" | "/music" | "/documents" | "/you" | "/manage"; label: MessageKey; icon: ReactNode; under: string[] };

const icon = (I: typeof UsersRound) => <I className="i" aria-hidden="true" />;
const PLACES: Place[] = [
  { to: "/", label: "nav.threads", icon: <Spool />, under: ["/threads/"] },
  { to: "/circle", label: "nav.circle", icon: icon(UsersRound), under: ["/people/", "/rooms/"] },
  { to: "/graph", label: "nav.graph", icon: <Arches />, under: [] },
  { to: "/music", label: "nav.music", icon: icon(Music2), under: [] },
  { to: "/documents", label: "nav.documents", icon: icon(FileText), under: ["/documents/", "/files"] },
  { to: "/you", label: "nav.you", icon: icon(UserRound), under: [] },
  { to: "/manage", label: "nav.manage", icon: icon(SlidersHorizontal), under: [] },
];

/** Whether a page is this place or one of those under it. */
const isAt = (p: Place, path: string) => path === p.to || p.under.some((u) => path.startsWith(u));

const WIDE = "(min-width: 1100px)";
const PHONE = "(max-width: 639px)";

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

/** Asks Nora who is signed in and opens the portal for them. Until she has said, there is no page at all. */
export function Frame() {
  const offline = useOffline();
  const { person, sure, asking } = session.use();
  const spoken = language.use();
  const { data, dataUpdatedAt, error, errorUpdateCount, refetch } = useQuery({ ...q.me(asking), refetchInterval: sure ? false : 5_000 });
  useEffect(onOthers, []);
  // The way to Nora went or came back: what she said before is no longer enough to send anything on.
  useEffect(() => {
    doubt();
    if (offline) recall();
    else void refetch({ cancelRefetch: false });
  }, [offline, refetch]);
  useEffect(() => {
    if (error) { if (!(error instanceof SignedOut)) { doubt(); recall(); } }
    else if (data?.payload) present(data.payload);
  }, [data, dataUpdatedAt, error]);
  if (error instanceof SignedOut) return <Navigate to="/sign-in" />;
  return person === null ? <Asking away={offline || errorUpdateCount > 0} /> : <Own key={person} ended={() => (doubt(), void refetch())}>{/* Said anew in another language; what was read stays. */}<Inside key={spoken} away={offline || !!error} /></Own>;
}

/** One person's portal, with what Nora answers them and no one else. */
function Own({ ended, children }: { ended: () => void; children: ReactNode }) {
  const open = useRef(true);
  const [cache] = useState(() => newCache(() => { if (open.current) ended(); }));
  useEffect(() => {
    open.current = true;
    return () => { open.current = false; };
  }, []);
  return <QueryClientProvider client={cache}>{children}</QueryClientProvider>;
}

function Asking({ away }: { away: boolean }) {
  return (
    <main className="gate asking">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        <p className="soft" role="status">{t(away ? "who.away" : "who.asking")}</p>
      </div>
    </main>
  );
}

/** Nora cannot say who is here, so nothing of hers is shown; what the last person here wrote is their own. */
function Away() {
  return (
    <div className="in">
      <h1>{t("away.title")}</h1>
      <p className="soft" style={{ marginTop: 8 }}>{t("away.line")}</p>
    </div>
  );
}

/** `away`: Nora cannot be reached, or cannot say who is here, so nothing new is read and nothing is sent. */
function Inside({ away }: { away: boolean }) {
  useLiveChanges();
  useSignalRead();
  useLooks();
  useSpeaker();
  const me = useMe();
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
  const convo = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!sheet) return;
    const was = document.activeElement as HTMLElement | null;
    convo.current?.focus();
    return () => was?.focus();
  }, [sheet]);

  const cls = ["frame", open ? (wide ? "" : "sheet") : "solo", away ? "offline" : ""].filter(Boolean).join(" ");
  return (
    <div className={cls}>
      <Rail inert={sheet} />
      <main className="main" inert={sheet}>
        <div className="off" role="status">
          <span>
            <WifiOff className="i" aria-hidden="true" />
            {away && t(offline ? "frame.offline" : "frame.away")}
          </span>
        </div>
        {wide && !open && (
          <Button className="talk" icon={<MessageCircle aria-hidden="true" />} onClick={() => talk.open.set(true)}>Nora</Button>
        )}
        {me ? <Suspense><Outlet /></Suspense> : <Away />}
      </main>
      <div className="scrim" onClick={() => talk.open.set(false)} />
      <Glaze className="convo" ref={convo} tabIndex={-1} role={sheet ? "dialog" : "complementary"} aria-modal={sheet || undefined} aria-label={t("talk.label")}>
        <CatchBoundary getResetKey={() => "talk"} errorComponent={Broken}>
          <Suspense><Conversation onClose={() => talk.open.set(false)} /></Suspense>
        </CatchBoundary>
      </Glaze>
      <Jump />
    </div>
  );
}

function Rail({ inert }: { inert: boolean }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const me = useMe();
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const wide = useMedia(WIDE);
  const mayManage = me?.may_manage ?? false;
  if (useMedia(PHONE)) return <div className="rail" inert={inert} onTouchEnd={onlyOnce}><Places path={path} manages={mayManage} /></div>;
  return (
    <Glaze role="navigation" className="rail" inert={inert} aria-label={t("nav.label")}>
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
        const here = isAt(p, path);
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
      {me && (
        <Link to="/you" className="me">
          <Avatar person={me.person} />
          <span>{me.person.name}</span>
        </Link>
      )}
    </Glaze>
  );
}

/** The menu acts as the finger lifts and is gone; the browser's own click would then press whatever lay under it. */
const onlyOnce = (e: TouchEvent) => { if ((e.target as Element).closest(".lg-menu-item")) e.preventDefault(); };

/** On a phone the places are behind one round button at the thumb. Nora is nearest to it, and opens over whatever is there. */
function Places({ path, manages }: { path: string; manages: boolean }) {
  const navigate = useNavigate();
  const places = PLACES.filter((p) => p.to !== "/manage" || manages);
  const named = (label: MessageKey, here: boolean) => <span aria-current={here ? "page" : undefined}>{t(label)}</span>;
  return (
    <Menu
      aria-label={t("nav.label")} icon={<MenuIcon className="i" aria-hidden="true" />}
      items={[
        ...places.map((p) => ({ label: named(p.label, isAt(p, path)), icon: p.icon, onSelect: () => void navigate({ to: p.to, viewTransition: true }) })),
        { label: named("nav.settings", path === "/settings"), icon: icon(Settings), onSelect: () => void navigate({ to: "/settings", viewTransition: true }) },
        "separator" as const,
        { label: "Nora", icon: <img src={emblem} alt="" />, onSelect: () => talk.open.set(true) },
      ]}
    />
  );
}

function NoraStatus() {
  const nora = useQuery(q.nora);
  const s = nora.data?.payload;
  return (
    <Link to="/nora" className="nstat">
      <Rosette size={40} />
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
    <SegmentedControl aria-label={t("settings.theme")} value={current} onValueChange={(o) => setTheme(o as Theme)} items={options.map((o) => ({ value: o, label: t(`settings.theme.${o}`) }))} />
  );
}

export { ThemeSwitch };
