import { Link, useNavigate } from "@tanstack/react-router";
import { KeyRound, MessageCircle } from "lucide-react";
import { useEffect, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { demo, sampled } from "../api/demo";
import { inLanguage, t } from "../i18n";
import { signedOut } from "../shell/session";
import { Brand } from "./Brand";
import { CodeSteps } from "./CodeSteps";

const STORY = ["signin.story.1", "signin.story.2", "signin.story.3", "signin.story.4"] as const;

const words = inLanguage((l) => new Intl.Segmenter(l, { granularity: "word" }));
/** A sentence in the pieces it may break between: its words, each with what follows it. */
function pieces(text: string): string[] {
  const all: string[] = [];
  for (const { segment, isWordLike } of words().segment(text)) isWordLike || !all.length ? all.push(segment) : all.push(all.pop() + segment);
  return all;
}

/** Only people Nora already knows sign in; nobody registers here. A code is the one way she serves so far, so only the sample asks which. */
export function SignIn() {
  const [byCode, setByCode] = useState(!sampled);
  const navigate = useNavigate();
  // Whoever was here before, the next person starts from nothing.
  useEffect(() => signedOut(), []);
  const enter = () => {
    // Other open pages may still show whoever was here before; they ask again now rather than once this one has loaded.
    signedOut();
    demo.signedIn.set(true);
    void navigate({ to: "/", viewTransition: true });
  };

  return (
    <div className="gate split">
      <section className="story">
        <h1 aria-label={t("signin.story")}>{pieces(t("signin.story")).map((w, i) => <span key={i} aria-hidden="true"><span style={{ animationDelay: `${i * 70}ms` }}>{w.trimEnd()}</span>{w.endsWith(" ") && " "}</span>)}</h1>
        <ol>
          {STORY.map((k, i) => <li key={k} className={i > 1 ? "will" : undefined} style={{ "--at": `${480 + i * 170}ms` } as CSSProperties}>{t(k)}</li>)}
        </ol>
      </section>
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        {!byCode && (
          <>
            <p className="soft" style={{ marginBottom: 8 }}>{t("signin.lede")}</p>
            <button className="b pri" onClick={enter}><KeyRound className="i" aria-hidden="true" />{t("signin.passkey")}</button>
            <button className="b" onClick={() => setByCode(true)}><MessageCircle className="i" aria-hidden="true" />{t("signin.code")}</button>
            <button className="b" onClick={enter}><Brand of="discord" />{t("signin.discord")}</button>
            <button className="b" onClick={enter}><Brand of="telegram" />{t("signin.telegram")}</button>
          </>
        )}
        {byCode && <CodeSteps done={enter} leave={sampled ? () => setByCode(false) : undefined} go={t("signin.go")} other={t("signin.otherWay")} />}
        <p className="small soft" style={{ marginTop: 16, textAlign: "center" }}>
          <Link to="/privacy">{t("legal.privacy")}</Link> · <Link to="/terms">{t("legal.terms")}</Link>
        </p>
      </div>
    </div>
  );
}
