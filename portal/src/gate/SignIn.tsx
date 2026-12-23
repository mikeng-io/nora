import { useRouter, useRouterState } from "@tanstack/react-router";
import { KeyRound, MessageCircle } from "lucide-react";
import { useEffect, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { demo, sampled } from "../api/demo";
import { inLanguage, t } from "../i18n";
import { neverLeft, signedOut } from "../shell/session";
import { Brand } from "./Brand";
import { CodeSteps } from "./CodeSteps";
import { LegalLinks } from "./Legal";

const STORY = ["signin.story.1", "signin.story.2", "signin.story.3", "signin.story.4"] as const;

const words = inLanguage((l) => new Intl.Segmenter(l, { granularity: "word" }));
/** A sentence in the pieces it may break between: its words, each with what follows it. */
function pieces(text: string): string[] {
  const all: string[] = [];
  for (const { segment, isWordLike } of words().segment(text)) isWordLike || !all.length ? all.push(segment) : all.push(all.pop() + segment);
  return all;
}

/** Only people Nora already knows sign in; nobody registers here. A code is the one way she serves so far, so only the sample asks which.
    `next` is the page they came for. */
export function SignIn({ next = "/" }: { next?: string }) {
  const [byCode, setByCode] = useState(!sampled);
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
        {!byCode && (
          <>
            <p className="soft" style={{ marginBottom: 8 }}>{t("signin.lede")}</p>
            <button className="b pri" onClick={enter}><KeyRound className="i" aria-hidden="true" />{t("signin.passkey")}</button>
            <button className="b" onClick={() => setByCode(true)}><MessageCircle className="i" aria-hidden="true" />{t("signin.code")}</button>
            <button className="b" onClick={enter}><Brand of="discord" />{t("signin.discord")}</button>
            <button className="b" onClick={enter}><Brand of="telegram" />{t("signin.telegram")}</button>
          </>
        )}
        {byCode && <CodeSteps stays done={enter} leave={sampled ? () => setByCode(false) : undefined} go={t("signin.go")} other={t("signin.otherWay")} />}
        <LegalLinks />
      </div>
    </main>
  );
}
