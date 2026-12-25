import { useQuery } from "@tanstack/react-query";
import { useRouter, useRouterState } from "@tanstack/react-router";
import { MessageCircle } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { api } from "../api/client";
import { demo } from "../api/demo";
import { q } from "../api/queries";
import { inLanguage, t } from "../i18n";
import { neverLeft, signedOut } from "../shell/session";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { awaited, codesTo, CodeSteps } from "./CodeSteps";
import { LegalLinks } from "./Legal";
import { Passkey, type End } from "./Passkey";
import { Provider, providersOf } from "./Provider";
import { cameBack, checked, take, undone } from "./returned";
import { canPasskey } from "./webauthn";

const STORY = ["signin.story.1", "signin.story.2", "signin.story.3", "signin.story.4"] as const;

/** What is said of a way back that opened nothing yet. Why Nora refuses one she does not say, so it is not guessed at. */
const CAME = { answer: "provider.checking", left: "provider.left", failed: "provider.failed", over: "provider.over", refused: "provider.refused", away: "provider.away", in: "provider.checking" } as const;

const words = inLanguage((l) => new Intl.Segmenter(l, { granularity: "word" }));
/** A sentence in the pieces it may break between: its words, each with what follows it. */
function pieces(text: string): string[] {
  const all: string[] = [];
  for (const { segment, isWordLike } of words().segment(text)) isWordLike || !all.length ? all.push(segment) : all.push(all.pop() + segment);
  return all;
}

/** What was shown opened a session, is refused, or could not be checked. One of the wrong form is refused as a question; any other failure is no word about it. */
const opened = async (call: Promise<{ data?: unknown; response: Response }>): Promise<End> => {
  const r = await call.catch(() => null);
  return r?.data ? "in" : r?.response.status === 401 || r?.response.status === 400 ? "refused" : "away";
};

/** Until Nora has said which ways there are. Where nothing keeps her running she is started for this very question, which takes seconds: so whoever
    waits longer than an answer takes is told, within two seconds of opening the page, and also about how long. */
function Awaited() {
  const [long, setLong] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setLong(true), Math.max(400, 1_500 - performance.now()));
    return () => clearTimeout(timer);
  }, []);
  return <><Waiting what={t("read.ways")} /><p className="small soft" role="status">{long && t("signin.waking")}</p></>;
}

/** Only people Nora already knows sign in; nobody registers here. She says which ways there are, and where that is a code alone it begins with it.
    `next` is the page they came for. */
export function SignIn({ next = "/" }: { next?: string }) {
  const ways = useQuery(q.ways), to = codesTo(ways.data?.code_platforms ?? []);
  // What she names is drawn only where this browser can do it.
  const byPasskey = !!ways.data?.passkey && canPasskey(), providers = providersOf(ways.data?.providers), choice = byPasskey || providers.length > 0;
  /** That she sends codes here, but not now, as no app works. The page asks again by itself. */
  const held = !!ways.data?.codes_unavailable;
  const unknown = ways.error ? <ReadNotice error={ways.error} what={t("read.ways")} /> : <Awaited />;
  /** How they came back from a platform's own page, and `answer` while Nora checks what it said. */
  const [back, setBack] = useState(() => { const it = cameBack(); return it && { inside: it.inside, again: !!it.again, at: it.provider, why: it.why as keyof typeof CAME }; });
  const came = useRef<HTMLParagraphElement>(null);
  // It is there as the page opens, where a screen reader tells of it only if it has the focus.
  useEffect(() => { if (back && back.why !== "answer") came.current?.focus(); }, [back]);
  const [chosen, setByCode] = useState(awaited), byCode = chosen || (!choice && (to.length > 0 || held));
  const { history } = useRouter();
  const ended = useRouterState({ select: (s) => s.location.state.ended });
  // Whoever was here before, the next person starts from nothing.
  useEffect(() => signedOut(ended || neverLeft()), []);
  const enter = () => {
    // Other open pages may still show whoever was here before; they ask again now rather than once this one has loaded.
    signedOut();
    demo.signedIn.set(true);
    // In the place of this page, so that Back does not lead to a form that is done with.
    history.replace(next);
  };

  useEffect(() => {
    const it = take();
    if (it?.why !== "answer") return;
    void opened(api.POST("/v1/sign-in/provider-session", { body: it.answer, referrerPolicy: "no-referrer" })).then((end) => {
      checked();
      if (end === "in") { enter(); undone.set(!!it.again); }
      else setBack({ inside: it.inside, again: !!it.again, at: it.provider, why: end });
    });
  }, []);

  const mark = <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>;
  return (
    <main className="gate split">
      <section className="story">
        {mark}
        <h1 aria-label={t("signin.story")}>{pieces(t("signin.story")).map((w, i) => <span key={i} aria-hidden="true"><span style={{ animationDelay: `${i * 70}ms` }}>{w.trimEnd()}</span>{w.endsWith(" ") && " "}</span>)}</h1>
        <p className="gist">{t("signin.gist")}</p>
        <ol>
          {STORY.map((k, i) => <li key={k} className={i > 1 ? "will" : undefined} style={{ "--at": `${480 + i * 170}ms` } as CSSProperties}>{t(k)}</li>)}
        </ol>
      </section>
      <div className="box">
        {mark}
        {ended && <p className="note" role="status">{t("signin.ended")}</p>}
        {back && <p ref={came} tabIndex={-1} className={back.why === "answer" ? "soft" : "note"} role="status">{t(CAME[back.why], back.at && { platform: t(`platform.${back.at}`) })}</p>}
        {back?.why === "answer" ? <Waiting /> : <>
          {back?.inside && <button className="b" onClick={() => { undone.set(back.again); history.replace(next); }}>{t("provider.stay")}</button>}
          {!byCode && !ways.data && unknown}
          {!byCode && ways.data && !choice && <p className="soft">{t("signin.noWay")}</p>}
          {!byCode && choice && (
            <>
              <p className="soft" style={{ marginBottom: 8 }}>{t("signin.lede")}</p>
              {byPasskey && <Passkey go="signin.passkey" check={(body) => opened(api.POST("/v1/sign-in/passkey-session", { body }))} done={enter} />}
              {to.length > 0 && <button className="b" onClick={() => setByCode(true)}><MessageCircle className="i" aria-hidden="true" />{t("signin.code")}</button>}
              {providers.map((p) => <Provider key={p} of={p} go="signin.provider" next={next} />)}
              <p className="small soft">{t("signin.stays")}</p>
            </>
          )}
          {byCode && <CodeSteps stays to={to} without={ways.data ? <p className="note" role="status">{t(held ? "signin.held" : "signin.noWay")}</p> : unknown} check={(body) => opened(api.POST("/v1/sign-in/session", { body }))} done={enter} leave={choice ? () => setByCode(false) : undefined} go={t("signin.go")} other={t("signin.otherWay")} />}
        </>}
        <LegalLinks />
      </div>
    </main>
  );
}
