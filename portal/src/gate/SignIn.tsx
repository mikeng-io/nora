import { Link, useNavigate } from "@tanstack/react-router";
import { KeyRound, MessageCircle } from "lucide-react";
import { SegmentedControl } from "glisse";
import { useEffect, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { api } from "../api/client";
import { demo } from "../api/demo";
import { inLanguage, t } from "../i18n";
import { signedOut } from "../shell/session";
import { Brand } from "./Brand";

type Step = { at: "choose" } | { at: "account" } | { at: "code"; challenge: string; platform: "signal" | "whatsapp" };

const STORY = ["signin.story.1", "signin.story.2", "signin.story.3", "signin.story.4"] as const;

const words = inLanguage((l) => new Intl.Segmenter(l, { granularity: "word" }));
/** A sentence in the pieces it may break between: its words, each with what follows it. */
function pieces(text: string): string[] {
  const all: string[] = [];
  for (const { segment, isWordLike } of words().segment(text)) isWordLike || !all.length ? all.push(segment) : all.push(all.pop() + segment);
  return all;
}

/** Only people Nora already knows sign in; nobody registers here. */
export function SignIn() {
  const [step, setStep] = useState<Step>({ at: "choose" });
  const [platform, setPlatform] = useState<"signal" | "whatsapp">("signal");
  const [account, setAccount] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();
  // Whoever was here before, the next person starts from nothing.
  useEffect(() => signedOut(), []);
  const enter = () => {
    // Other open pages may still show whoever was here before; they ask again now rather than once this one has loaded.
    signedOut();
    demo.signedIn.set(true);
    void navigate({ to: "/", viewTransition: true });
  };

  const askCode = async () => {
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/code", { body: { platform, account } }).catch(() => null);
    setBusy(false);
    if (r?.data) setStep({ at: "code", challenge: r.data.challenge_id, platform });
    else setError(t("signin.unavailable"));
  };
  const checkCode = async (challenge: string) => {
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/session", { body: { challenge_id: challenge, code } }).catch(() => null);
    setBusy(false);
    if (r?.data) enter();
    else setError(!r || r.response.status === 503 ? t("signin.unavailable") : t("signin.wrongCode"));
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
        {step.at === "choose" && (
          <>
            <p className="soft" style={{ marginBottom: 8 }}>{t("signin.lede")}</p>
            <button className="b pri" onClick={enter}><KeyRound className="i" aria-hidden="true" />{t("signin.passkey")}</button>
            <button className="b" onClick={() => setStep({ at: "account" })}><MessageCircle className="i" aria-hidden="true" />{t("signin.code")}</button>
            <button className="b" onClick={enter}><Brand of="discord" />{t("signin.discord")}</button>
            <button className="b" onClick={enter}><Brand of="telegram" />{t("signin.telegram")}</button>
          </>
        )}
        {step.at === "account" && (
          <form className="box" onSubmit={(e) => (e.preventDefault(), void askCode())}>
            <p className="soft">{t("signin.codeLede")}</p>
            <SegmentedControl aria-label={t("signin.where")} value={platform} onValueChange={(p) => setPlatform(p as typeof platform)} items={(["signal", "whatsapp"] as const).map((p) => ({ value: p, label: t(`platform.${p}`) }))} />
            <div className="field">
              <label htmlFor="acct">{t(platform === "signal" ? "signin.accountSignal" : "signin.accountWhatsapp")}</label>
              <input id="acct" className="input" autoComplete="tel" value={account} onChange={(e) => setAccount(e.target.value)} required />
            </div>
            {error && <p className="note bad">{error}</p>}
            <button className="b pri" disabled={busy}>{t("signin.sendCode")}</button>
            <button type="button" className="b q" onClick={() => setStep({ at: "choose" })}>{t("signin.otherWay")}</button>
          </form>
        )}
        {step.at === "code" && (
          <form className="box" onSubmit={(e) => (e.preventDefault(), void checkCode(step.challenge))}>
            <p className="soft">{t("signin.codeSent", { platform: t(`platform.${step.platform}`) })}</p>
            <div className="field">
              <label htmlFor="code">{t("signin.codeLabel")}</label>
              <input id="code" className="input mono" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required />
            </div>
            <p className="small soft">{t("sample.codeHint")}</p>
            {error && <p className="note bad">{error}</p>}
            <button className="b pri" disabled={busy}>{t("signin.go")}</button>
            <button type="button" className="b q" onClick={() => setStep({ at: "account" })}>{t("signin.again")}</button>
          </form>
        )}
        <p className="small soft" style={{ marginTop: 16, textAlign: "center" }}>
          <Link to="/privacy">{t("legal.privacy")}</Link> · <Link to="/terms">{t("legal.terms")}</Link>
        </p>
      </div>
    </div>
  );
}
