import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import { ScanFace, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { q } from "../api/queries";
import type { Schemas } from "../api/client";
import { submit } from "../api/submit";
import { t } from "../i18n";
import { useProving, withProof } from "../shell/proof";
import { facesAsked, session } from "../shell/session";
import { store } from "../shell/store";
import { settle, useActHere } from "./keyboard";

/** Says yes or no to being recognised. A yes needs proof that it is them; a no only takes away, so it needs none. */
export function useRecognition() {
  const client = useQueryClient(), { act, busy, failure } = useActHere();
  const turn = async (to: "on" | "off") => {
    const done = await act((person) => {
      const say = () => submit("/v1/management/operations", person, { kind: to === "on" ? "turn_on_recognition" : "turn_off_recognition" });
      return to === "on" ? withProof(say) : say();
    });
    // Nora said it is done, so that stands even when she cannot be read right after.
    if (done) client.setQueryData(q.recognition.queryKey, { outcome: "ok", when: new Date().toISOString(), payload: { state: to, since: new Date().toISOString(), told: true, everywhere: true, group_pictures: client.getQueryData(q.recognition.queryKey)?.payload?.group_pictures ?? false } });
    // With a no her names of them go everywhere, so nothing that was read with them stays.
    if (done) for (const key of ["pictures", "references"]) void client[to === "off" ? "resetQueries" : "invalidateQueries"]({ queryKey: [key] });
    await client.invalidateQueries({ queryKey: q.recognition.queryKey });
    return done;
  };
  return { turn, busy, failure };
}

const Plain = (props: ComponentProps<"button">) => <button className="b" {...props} />;

/** What a yes and a no mean, and both answers, neither of them put first. */
export function FaceAnswers({ by, busy, chats, onAnswer, Answer = Plain }: { by: string; busy: boolean; /** Whether she names people in group chats too. */ chats: boolean | undefined; onAnswer: (to: "on" | "off") => void; /** What draws an answer: the card here is drawn by the old stylesheet, the page under You by the ready set. */ Answer?: (props: ComponentProps<"button">) => ReactNode }) {
  return (
    <>
      <p>{t("faces.would")}{chats && <> {t("faces.chats")}</>}</p>
      <p>{t("faces.without")}</p>
      <p className="small soft">{t("faces.measures")} <Link to="/privacy">{t("faces.more")}</Link></p>
      <div className="yesno">
        <Answer aria-describedby={by} disabled={busy} onClick={() => onAnswer("on")}>{t("faces.yes")}</Answer>
        <Answer aria-describedby={by} disabled={busy} onClick={() => onAnswer("off")}>{t("faces.no")}</Answer>
      </div>
    </>
  );
}

/** Where the question has no place: a page still empty, which speaks for itself, the map and the graph, where it stands already, under an open window, and beside anything else that waits for an answer or says what happened. */
const TAKEN = ".world, .faceq, .undone, .drafts, .renewed, .leave, .forgets, dialog[open], [role=dialog]";
/** What the frame puts in `<main>` itself, not the page inside it. */
const CHROME = ".off, .clocks, .talk, .undone, .faceask";

/** Whether the question may stand on this page. It never comes into a page that already stands without it:
 * if recognition had not answered (or something else held the page) when the page showed, it waits for the next page. */
function useGate(path: string, wants: boolean, told: boolean): boolean {
  const [gate, setGate] = useState<{ path: string; state: "wait" | "show" | "miss"; ready: boolean }>({ path, state: "wait", ready: false });
  useLayoutEffect(() => {
    const main = document.querySelector("main");
    if (!main) return;
    // A page may keep a side that is not shown, which takes nothing; React <Suspense> hides suspended children with display: none.
    const seen = (what: string) => [...main.querySelectorAll(what)].some((el) => !el.closest("[hidden]"));
    const hasPage = () => [...main.children].some((el) => !el.matches(CHROME) && !el.hasAttribute("hidden") && (el as HTMLElement).style.display !== "none");
    const look = () => {
      if (!hasPage()) {
        setGate((g) => (g.path === path && !g.ready ? g : { path, state: g.path === path ? g.state : "wait", ready: false }));
        return;
      }
      if (seen(".tacked")) return;
      const room = !seen(TAKEN) && (told || !seen(".begins"));
      setGate((g) => {
        const s = g.path === path ? g.state : "wait";
        if (s === "miss") return g.path === path && g.ready ? g : { path, state: "miss", ready: true };
        if (s === "show") return room ? (g.path === path && g.ready ? g : { path, state: "show", ready: true }) : { path, state: "miss", ready: true };
        return { path, state: wants && room ? "show" : "miss", ready: true };
      });
    };
    const watch = new MutationObserver(look);
    watch.observe(main, { childList: true, subtree: true, attributeFilter: ["hidden", "open", "style"] });
    look();
    return () => watch.disconnect();
  }, [path, wants, told]);
  return gate.path === path && gate.state === "show" && gate.ready && wants;
}

/** Whom it was put to since the page was loaded, and whether they closed it. */
const put = store<{ stay: string; closed: boolean } | null>(null);

/** They were led to the question under You, so that it does not come to them a second time. */
export function facesLed(person: string) {
  const stay = facesAsked.stay(person);
  facesAsked.keep(stay);
  put.set({ stay, closed: true });
}

/** What is said once to whoever is recognised without having been asked, or in more pictures than they said yes to, and the way out beside it. */
function FaceTold({ own, busy, onOff, onYes, onClose }: { own: Schemas["RecognitionItem"]; busy: boolean; onOff: () => void; onYes: () => void; onClose: () => void }) {
  const partly = own.everywhere === false;
  return (
    <>
      <p>{own.state === "on" ? t("faces.chatsNew") : <>{t("faces.includedHow")}{own.group_pictures && <> {t("faces.chats")}</>}</>}</p>
      <p>{t("faces.includedOff")}</p>
      {partly && <p>{t("faces.partly")}</p>}
      <p className="small soft"><Link to="/privacy">{t("faces.more")}</Link></p>
      <div className="yesno">
        <button className="b" aria-describedby="faces-title" disabled={busy} onClick={onOff}>{t("you.recognition.offConfirm")}</button>
        {partly && <button className="b" aria-describedby="faces-title" disabled={busy} onClick={onYes}>{t("faces.yesThere")}</button>}
        <button className="b" aria-describedby="faces-title" disabled={busy} onClick={onClose}>{t("faces.understood")}</button>
      </div>
    </>
  );
}

/** Asks once after signing in whether Nora may learn their face, as a row in the page that can be put aside. Closed or passed over it is no answer, and nothing is sent.
 * Where they are recognised without being asked, or in more than they were asked of, it tells them so instead, until they closed it once on any device. */
export function FacesAsked() {
  const { person } = session.use(), { data, isError } = useQuery(q.recognition), client = useQueryClient();
  // Follow the resolved route so `<Outlet />` has already swapped when the new page is checked.
  const path = useRouterState({ select: (s) => s.resolvedLocation?.pathname ?? s.location.pathname });
  const { turn, busy, failure } = useRecognition(), here = put.use();
  /** What they said, told on the page where they said it. */
  const [said, setSaid] = useState<"on" | "off" | null>(null);
  useEffect(() => setSaid(null), [path]);
  const stay = person === null ? "" : facesAsked.stay(person);
  const open = person !== null && (here?.stay === stay ? !here.closed : !facesAsked.of(stay));
  const own = data?.payload, told = own?.state === "included" || own?.state === "on";
  // A failed answer is told here, also when she cannot be read right after.
  const wants = person !== null && !said && (own?.state === "unanswered" || (told && own.told === false)) && (!isError || !!failure) && open;
  const shown = useGate(path, wants, told);
  const onSeen = useCallback(() => {
    if (!stay) return;
    facesAsked.keep(stay);
    put.set({ stay, closed: false });
  }, [stay]);
  if (person === null) return null;
  const close = () => {
    facesAsked.keep(stay);
    put.set({ stay, closed: true });
    setSaid(null);
    requestAnimationFrame(() => {
      const inView = (el: HTMLElement) => { const r = el.getBoundingClientRect(); return r.height > 0 && r.bottom > 0 && r.top < innerHeight; };
      const near = [...document.querySelectorAll<HTMLElement>("main :is(a, button)")].filter((el) => !el.closest("[hidden], .faceask") && inView(el)).at(-1);
      if (near) settle(near);
      else { const main = document.querySelector<HTMLElement>("main"); if (main) { main.tabIndex = -1; settle(main); } }
    });
  };
  /** Unless Nora took note that they were told, they are told again when they next sign in. */
  const understood = () => {
    close();
    void submit("/v1/management/operations", person, { kind: "acknowledge_recognition" }).catch(() => undefined).then(() => client.invalidateQueries({ queryKey: q.recognition.queryKey }));
  };
  const answer = async (to: "on" | "off") => {
    if (!(await turn(to))) return;
    setSaid(to);
    requestAnimationFrame(() => settle(document.querySelector<HTMLElement>(".faceask .ib")));
  };
  if (said) return <Card title={t(said === "on" ? "faces.saidYes" : "faces.saidNo")} close={close} label={t("faces.done")}><p role="status">{t(said === "on" ? "faces.afterYes" : "faces.afterNo")}</p></Card>;
  return shown ? (
    <Card title={t(told ? "faces.included" : "faces.title")} close={told ? understood : close} label={t(told ? "faces.done" : "faces.close")} onSeen={onSeen}>
      {told ? <FaceTold own={own!} busy={busy} onOff={() => void answer("off")} onYes={() => void answer("on")} onClose={understood} /> : <FaceAnswers by="faces-title" busy={busy} chats={own?.group_pictures} onAnswer={(to) => void answer(to)} />}
      {failure}
    </Card>
  ) : null;
}

/** Whether a window is open over the page, so the row does not show beside another question. */
function useUnder(): boolean {
  const [under, setUnder] = useState(false);
  useLayoutEffect(() => {
    const look = () => setUnder(!!document.querySelector("dialog[open]")), watch = new MutationObserver(look);
    watch.observe(document.body, { childList: true, subtree: true, attributeFilter: ["open"] });
    look();
    return () => { watch.disconnect(); };
  }, []);
  return under;
}

function Card({ title, label, close, onSeen, children }: { title: string; label: string; close: () => void; onSeen?: () => void; children: ReactNode }) {
  // It keeps its place in the page, so that the keyboard finds back to it.
  const proving = useProving(), under = useUnder(), box = useRef<HTMLElement>(null);
  // Counts as asked only once the row with the answer buttons stays in view (not a brief flash while a page finishes drawing).
  useEffect(() => {
    const target = box.current?.querySelector(".yesno") ?? box.current;
    if (!onSeen || proving || under || !target || typeof IntersectionObserver === "undefined") return;
    let dwell: ReturnType<typeof setTimeout> | undefined;
    const watch = new IntersectionObserver((entries) => {
      const shown = entries.some((e) => e.isIntersecting && e.intersectionRatio >= 0.95);
      clearTimeout(dwell);
      if (shown) dwell = setTimeout(() => { onSeen(); watch.disconnect(); }, 300);
    }, { threshold: 0.95 });
    watch.observe(target);
    return () => { clearTimeout(dwell); watch.disconnect(); };
  }, [onSeen, proving, under]);
  return (
    <section ref={box} className="faceask" data-under={under || undefined} hidden={proving} aria-labelledby="faces-title" onKeyDown={(e) => { if (e.key === "Escape") (e.preventDefault(), close()); }}>
      <header>
        <ScanFace className="i" aria-hidden="true" />
        <h2 id="faces-title">{title}</h2>
        <button className="ib" aria-label={label} title={label} onClick={close}><X className="i" aria-hidden="true" /></button>
      </header>
      {children}
    </section>
  );
}
