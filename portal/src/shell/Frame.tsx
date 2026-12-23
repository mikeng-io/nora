import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { CatchBoundary, Link, Navigate, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";
import { MessageCircle, Search, Settings, WifiOff } from "lucide-react";
import { Button, SegmentedControl } from "glisse";
import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { newCache } from "../api/cache";
import { SignedOut } from "../api/client";
import { q } from "../api/queries";
import { NowMap } from "../circle/Now";
import { useSignalRead } from "../circle/signal";
import { Wrote } from "../conversation/Wrote";
import { beside, besideMap, talk, toTalk, WIDE } from "../conversation/state";
import { useStep } from "../conversation/step";
import { useSpeaker } from "../music/useSpeaker";
import { language, t } from "../i18n";
import { Glaze } from "./Glaze";
import { clock } from "../time";
import { unitsOf } from "../threads/data";
import { Jump, jump } from "./Jump";
import { Broken } from "./Lost";
import { doubt, onOthers, present, recall, session, useManages, useMe } from "./session";
import { useLiveChanges } from "./live";
import { Waiting } from "./states";
import { useOffline } from "./online";
import { Avatar, useLooks } from "./people";
import { isAt, PLACES, Places } from "./Places";
import { ProofAsked } from "./proof";
import { setTheme, theme, type Theme } from "./theme";
import { Lamp } from "../status/Lamp";
import { Rosette } from "../thread/Rosette";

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
  const wide = useMedia(WIDE), over = !beside.use();
  const map = useRouterState({ select: (s) => s.location.pathname === "/circle" });
  // Before it is drawn, or it would lie over the map for a moment.
  useLayoutEffect(() => besideMap(map), [map]);
  useStep();
  // An address that asks for the conversation says so once: it opens, and the address is the page's own again.
  const navigate = useNavigate(), asked = useRouterState({ select: (s) => "talk" in s.location.search });
  useEffect(() => {
    if (asked) void navigate({ to: ".", search: ({ talk: _, ...rest }) => rest, hash: true, replace: true, viewTransition: false }).then(() => talk.open.set(true));
  }, [asked, navigate]);
  useEffect(() => {
    // A dialog over the conversation is closed by itself.
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && !(e.target as Element).closest?.("dialog") && !beside.get() && talk.open.set(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, []);

  // Over the page the conversation takes the focus, and gives it back when it closes.
  const sheet = open && over;
  const convo = useRef<HTMLDivElement>(null), opener = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!sheet) return;
    const was = document.activeElement as HTMLElement | null;
    convo.current?.focus();
    // Its own button makes way for it, and is there again once it has closed.
    return () => { if (was?.isConnected && was !== document.body) was.focus(); else requestAnimationFrame(() => opener.current?.focus({ preventScroll: true })); };
  }, [sheet]);

  // Beside the page it takes no focus with it when it goes: that returns to what opens it again.
  const close = () => {
    talk.open.set(false);
    if (wide) requestAnimationFrame(() => opener.current?.focus({ preventScroll: true }));
  };

  const cls = ["frame", over ? "over" : "", open ? (over ? "sheet" : "") : "solo", away ? "offline" : ""].filter(Boolean).join(" ");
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
          <Button ref={opener} className="talk" icon={<MessageCircle aria-hidden="true" />} onClick={toTalk}>Nora<Wrote /></Button>
        )}
        {me ? <Suspense><Outlet /></Suspense> : <Away />}
      </main>
      <div className="scrim" onClick={() => talk.open.set(false)} />
      <Glaze className="convo" ref={convo} tabIndex={-1} role={sheet ? "dialog" : "complementary"} aria-modal={sheet || undefined} aria-label={t("talk.label")}>
        <CatchBoundary getResetKey={() => "talk"} errorComponent={Broken}>
          <Suspense><Conversation onClose={close} away={sheet && away} /></Suspense>
        </CatchBoundary>
      </Glaze>
      <Jump />
      <ProofAsked />
    </div>
  );
}

function Rail({ inert }: { inert: boolean }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const me = useMe();
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const wide = useMedia(WIDE);
  const mayManage = useManages();
  if (useMedia(PHONE)) return <div className="rail" inert={inert}><Places path={path} manages={mayManage} /></div>;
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
            {p.to === "/status" && <Lamp />}
          </Link>
        );
      })}
      <button className="nav nora" onClick={() => talk.open.set(!talk.open.get())}>
        <img className="nv" src={emblem} alt="" />
        <span className="l">Nora</span>
        <span className="sr">{t("talk.open")}</span>
        <Wrote />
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

export function NoraStatus() {
  const nora = useQuery(q.nora);
  const s = nora.data?.payload;
  return (
    <Link to="/nora" className="nstat">
      <Rosette size={40} />
      <div>
        <b>{s ? t(`nora.state.${s.state}`) : !nora.isPending && t("nora.state.unknown")}</b>
        {nora.isPending && <Waiting what={t("read.nora")} like="words" many={2} />}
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
