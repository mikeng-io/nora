import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { CatchBoundary, Link, Outlet, useNavigate, useRouter, useRouterState } from "@tanstack/react-router";
import { MessageCircle, Settings, WifiOff } from "lucide-react";
import { Button } from "glisse";
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { newCache } from "../api/cache";
import { SignedOut } from "../api/client";
import { q, saidAlready } from "../api/queries";
import { NowMap } from "../circle/Now";
import { useSignalRead } from "../circle/signal";
import { Wrote } from "../conversation/Wrote";
import { beside, besidePage, talk, toTalk, WIDE } from "../conversation/state";
import { useStep } from "../conversation/step";
import { SoundKey, SoundMark } from "../music/Sounding";
import { useSpeaker } from "../music/useSpeaker";
import { useApps } from "../apps/apps";
import { language, t } from "../i18n";
import { undone } from "../gate/returned";
import { wanted } from "../gate/way";
import { toPage } from "./arrive";
import { Glaze } from "./Glaze";
import { useUnits } from "../threads/data";
import { group, pick } from "../threads/group";
import { Find, Jump } from "./Jump";
import { Again, Broken } from "./Lost";
import { opening, Opened } from "./opening";
import { doubt, endedItself, onOthers, present, recall, session, useManageNamed, useMe } from "./session";
import { useLiveChanges } from "./live";
import { Waiting, Waking } from "./states";
import { Clocks } from "./Clocks";
import { useOffline } from "./online";
import { attempt } from "./store";
import { opened } from "./ahead";
import { calm, useCalm } from "./calm";
import { Avatar, useLooks } from "./people";
import { useOthers } from "./others";
import { appIcon, AppName, APPS_AFTER, isAt, Places, usePlaces } from "./Places";
import { ProofAsked } from "./proof";
import { useRings } from "./rings";
import { FacesAsked } from "../you/Faces";
import { Lamp } from "../status/Lamp";
import { useHer } from "../thread/her";
import { Rosette } from "../thread/Rosette";

/** Where the places are behind one round button: on a phone, also one that is held sideways. */
const PHONE = "(max-width: 639px), (max-width: 1099px) and (max-height: 580px)";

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

/** The menu's choice of light or dark comes by itself, for what draws it is large and a phone's menu has none. */
const ThemeSwitch = lazy(() => import("./Schemes").then((m) => ({ default: m.ThemeSwitch })));

/** The control panel has a menu of its own, which comes with it: few people ever open it. */
const PanelMenu = lazy(() => import("../panel/Menu"));
/** What the name opens where other agents run here. It comes by itself, for hardly anybody is told of one. */
const Named = lazy(() => import("./Named").then((m) => ({ default: m.Named })));
const BRAND = "NORA";
const isPanel = (path: string) => /^\/panel(\/|$)/.test(path);

/** Whether somebody was here since this tab was last sent to an address. Going back from the sign-in page opens the frame anew, after a reload
    too, and it has to know. */
const HERE = "nora/here";
let shown = attempt(() => sessionStorage.getItem(HERE) !== null && (performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming).type !== "navigate", false);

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
  // Whoever comes after somebody who left starts from nothing. A link opened here first, or a session that ended by itself, goes on where it was.
  useEffect(() => {
    if (person === null || shown) return;
    shown = true;
    attempt(() => sessionStorage.setItem(HERE, ""), undefined);
  }, [person]);
  if (error instanceof SignedOut) {
    const ended = person !== null || (shown && endedItself());
    return <ToSignIn ended={ended} left={shown && !ended} />;
  }
  return person === null ? <Asking away={offline || errorUpdateCount > 0} /> : <Own key={person} said={data?.payload?.person.id === person ? data : undefined} ended={() => (doubt(), void refetch())}>{/* Said anew in another language; what was read stays. */}<Inside key={spoken} away={offline || !!error} /></Own>;
}

/** Leaves for the sign-in page, in the place of the page that could not open: Back would only lead here again. */
function ToSignIn({ ended, left }: { ended: boolean; left: boolean }) {
  const router = useRouter();
  useEffect(() => {
    const next = left ? undefined : wanted(router.state.location.href);
    void router.navigate({ to: "/sign-in", search: next ? { next } : {}, state: { ended }, replace: true });
  }, []);
  return null;
}

/** One person's portal, with what Nora answers them and no one else. */
function Own({ said, ended, children }: { said: Parameters<typeof saidAlready>[1] | undefined; ended: () => void; children: ReactNode }) {
  const open = useRef(true);
  const [cache] = useState(() => {
    const own = newCache(() => { if (open.current) ended(); });
    if (said) saidAlready(own, said);
    calm.set(false);
    return own;
  });
  useEffect(() => {
    open.current = true;
    opened.set(cache);
    return () => { open.current = false; opened.set(null); };
  }, [cache]);
  return <QueryClientProvider client={cache}>{children}</QueryClientProvider>;
}

function Asking({ away }: { away: boolean }) {
  // The shape of the page stands already for whoever was last here, and stays until she has said that it is them.
  if (opening() && !away) return <><p className="sr" role="status">{t("who.asking")}</p><Waking over /></>;
  return (
    <main className="gate asking">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        <p className="soft" role="status">{t(away ? "who.away" : "who.asking")}</p>
        {away ? <Again /> : <Waking />}
        <Opened />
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
      <Again />
    </div>
  );
}

/** What somebody wanted to do when they left to sign in again was not done. It is said until they do something like it, or go elsewhere. */
function Undone() {
  const is = undone.use(), path = useRouterState({ select: (s) => s.location.pathname }), at = useRef(path), line = useRef<HTMLParagraphElement>(null);
  useEffect(() => { if (path !== at.current) undone.set(false); at.current = path; }, [path]);
  useEffect(() => { if (is) line.current?.focus({ preventScroll: true }); }, [is]);
  return is && <div className="undone"><p ref={line} tabIndex={-1} className="note" role="status">{t("proof.undone")}</p></div>;
}

/** `away`: Nora cannot be reached, or cannot say who is here, so nothing new is read and nothing is sent. */
function Inside({ away }: { away: boolean }) {
  useLiveChanges();
  useSignalRead();
  useLooks();
  useSpeaker();
  useCalm();
  const me = useMe();
  useRings(me?.person.id);
  const offline = useOffline();
  const open = talk.open.use(), rest = calm.use();
  const wide = useMedia(WIDE), over = !beside.use();
  const page = useRouterState({ select: ({ location: { pathname } }) => (pathname === "/circle" ? "map" : isPanel(pathname) ? "panel" : null) });
  // Before it is drawn, or it would lie over the page for a moment.
  useLayoutEffect(() => besidePage(page), [page]);
  useStep();
  // An address that asks for the conversation says so once: it opens, and the address is the page's own again.
  const navigate = useNavigate(), asked = useRouterState({ select: (s) => (s.location.search as { talk?: unknown }).talk !== undefined });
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
      <button className="skip b" inert={sheet} onClick={toPage}>{t("frame.skip")}</button>
      <Rail inert={sheet} />
      <main className="main" inert={sheet}>
        <div className="off" role="status">
          <span>
            <WifiOff className="i" aria-hidden="true" />
            {away && t(offline ? "frame.offline" : "frame.away")}
          </span>
        </div>
        <Clocks />
        {wide && !open && (
          <Button ref={opener} className="talk" icon={<MessageCircle aria-hidden="true" />} onClick={toTalk}><span>Nora</span><Wrote /></Button>
        )}
        <Undone />
        {me ? <Suspense><Outlet /><Opened /></Suspense> : <><Away /><Opened /></>}
        {/* What is asked of somebody as a person does not come between their work as an administrator. */}
        {me && page !== "panel" && <FacesAsked />}
      </main>
      <div className="scrim" onClick={() => talk.open.set(false)} />
      <Glaze className="convo" ref={convo} tabIndex={-1} role={sheet ? "dialog" : "complementary"} aria-modal={sheet || undefined} aria-label={t("talk.label")}>
        <CatchBoundary getResetKey={() => "talk"} errorComponent={Broken}>
          <Suspense>{rest && <Conversation onClose={close} away={sheet && away} />}</Suspense>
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
  const { units } = useUnits(), unit = pick(units, null, group.use());
  const wide = useMedia(WIDE), rest = calm.use();
  const mayManage = useManageNamed(), places = usePlaces(mayManage), apps = useApps(), others = useOthers();
  const phone = useMedia(PHONE);
  if (isPanel(path)) {
    const menu = <Suspense><PanelMenu path={path} phone={phone} /></Suspense>;
    return phone ? <div className="rail" inert={inert}>{menu}</div> : <Glaze className="rail" inert={inert}>{menu}</Glaze>;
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
            {p.to === "/status" && <Lamp />}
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
