import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { CatchBoundary, Outlet, useNavigate, useRouter, useRouterState } from "@tanstack/react-router";
import { MessageCircle, WifiOff } from "lucide-react";
import { Button } from "glisse";
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { newCache } from "../api/cache";
import { SignedOut } from "../api/client";
import { q, saidAlready } from "../api/queries";
import { useSignalRead } from "../circle/signal";
import { beside, besidePage, talk, toTalk } from "../conversation/state";
import { useStep } from "../conversation/step";
import { Wrote } from "../conversation/Wrote";
import { undone } from "../gate/returned";
import { wanted } from "../gate/way";
import { language, t } from "../i18n";
import { useSpeaker } from "../music/useSpeaker";
import { FacesAsked } from "../you/Faces";
import { opened } from "./ahead";
import { toPage } from "./arrive";
import { calm, useCalm } from "./calm";
import { Clocks } from "./Clocks";
import { Glaze } from "./Glaze";
import { Jump } from "./Jump";
import { useLiveChanges } from "./live";
import { Again, Broken } from "./Lost";
import { useOffline } from "./online";
import { Opened, opening } from "./opening";
import { useLooks } from "./people";
import { ProofAsked } from "./proof";
import { isPanel, NoraStatus, onWide, Rail } from "./Rail";
import { useRings } from "./rings";
import { doubt, endedItself, onOthers, present, recall, session, useMe } from "./session";
import { Waking } from "./states";
import { attempt } from "./store";

export { NoraStatus };

/** The page comes first; the conversation and what draws its cards follow. */
const Conversation = lazy(() => import("../conversation/Conversation"));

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

/** Manages the conversation overlay's URL query trigger, Escape key, and focus transfer. */
function useConversationOverlay(sheet: boolean) {
  const navigate = useNavigate();
  const asked = useRouterState({ select: (s) => (s.location.search as { talk?: unknown }).talk !== undefined });
  const convo = useRef<HTMLDivElement>(null), opener = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (asked) void navigate({ to: ".", search: ({ talk: _, ...rest }) => rest, hash: true, replace: true, viewTransition: false }).then(() => talk.open.set(true));
  }, [asked, navigate]);
  useEffect(() => {
    // A dialog over the conversation is closed by itself.
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && !(e.target as Element).closest?.("dialog") && !beside.get() && talk.open.set(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, []);
  useEffect(() => {
    if (!sheet) return;
    const was = document.activeElement as HTMLElement | null;
    convo.current?.focus();
    // Its own button makes way for it, and is there again once it has closed.
    return () => { if (was?.isConnected && was !== document.body) was.focus(); else requestAnimationFrame(() => opener.current?.focus({ preventScroll: true })); };
  }, [sheet]);
  return { convo, opener };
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
  const wide = onWide.use(), over = !beside.use();
  const page = useRouterState({ select: ({ location: { pathname } }) => (pathname === "/circle" ? "map" : isPanel(pathname) ? "panel" : null) });
  // Before it is drawn, or it would lie over the page for a moment.
  useLayoutEffect(() => besidePage(page), [page]);
  useStep();

  const sheet = open && over;
  const { convo, opener } = useConversationOverlay(sheet);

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
        {/* What is asked of somebody as a person does not come between their work as an administrator, follows the page heading, and waits inside Suspense with lazy pages. */}
        {me ? <Suspense><Outlet /><Opened />{page !== "panel" && <FacesAsked />}</Suspense> : <><Away /><Opened /></>}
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
