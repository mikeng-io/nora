import { SegmentedControl } from "glisse";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { sampled } from "../api/demo";
import { t } from "../i18n";
import { attempt } from "../shell/store";
import type { End } from "./Passkey";

const PLATFORMS = ["signal", "whatsapp"] as const;
type Platform = (typeof PLATFORMS)[number];
/** Those of the places she names where a code can be sent from here. */
export const codesTo = (named: string[]) => PLATFORMS.filter((p) => named.includes(p));
type Sent = { challenge: string; platform: Platform; at: number };

/** Which code was asked for. A phone may let the page go while somebody looks for the code in the other app, so the tab keeps it, though never the number. */
const ASKED = "nora/code";
/** Longer than a code lives. */
const KEPT = 10 * 60_000;
const kept = () => attempt(() => { const sent = JSON.parse(sessionStorage.getItem(ASKED)!) as Sent | null; return sent && Date.now() - sent.at < KEPT ? sent : null; }, null);
/** Whether a code was asked for in this tab and may still be given. */
export const awaited = () => kept() !== null;
const keep = (sent: Sent | null) => attempt(() => (sent ? sessionStorage.setItem(ASKED, JSON.stringify(sent)) : sessionStorage.removeItem(ASKED)), undefined);

/** What a Chinese keyboard writes wide, as the plain digits it stands for, without what people and address books put between them. */
const digits = (typed: string) => typed.normalize("NFKC").replace(/[^\d+]/g, "");
/** The one form a number is sent in, or null where it does not say its country. Two noughts are how many phones write the plus. */
const dialled = (typed: string) => { const number = digits(typed).replace(/^00/, "+"); return /^\+\d/.test(number) ? number : null; };

/** A code that Nora writes to an account she knows: which account, then the code. `check` is what it is good for. */
export function CodeSteps({ to = [...PLATFORMS], check, done, leave, go, other, stays = false }: {
  to?: Platform[]; check: (shown: { challenge_id: string; code: string }) => Promise<End>;
  /** Called once the code was taken, even if the form has been closed by then. The code is used, so the form waits for it. */
  done: () => void | Promise<void>;
  /** Left out where there is no other way to go. */
  leave?: () => void; go: string; other?: string;
  /** Whether it is a page of its own, which goes on after a reload. */
  stays?: boolean;
}) {
  const [sent, setSent] = useState(stays ? kept : null);
  const [platform, setPlatform] = useState<Platform>(to[0] ?? "signal");
  const [account, setAccount] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const step = useRef(sent);
  // The next field takes the focus, and says by itself what it waits for. A page that opens leaves it alone.
  useEffect(() => {
    if (step.current !== sent) field.current?.focus();
    step.current = sent;
  }, [sent]);

  const turn = (next: Sent | null) => {
    if (stays) keep(next);
    setSent(next);
    setCode("");
    setError(null);
  };
  const fail = (why: string) => {
    setError(why);
    field.current?.focus();
    field.current?.select();
  };

  const askCode = async () => {
    const number = dialled(account);
    if (!number) return fail(t("signin.noCountry"));
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/code", { body: { platform, account: number } }).catch(() => null);
    setBusy(false);
    if (r?.data) turn({ challenge: r.data.challenge_id, platform, at: Date.now() });
    else fail(t("signin.unavailable"));
  };
  const checkCode = async (challenge: string) => {
    setBusy(true);
    setError(null);
    const end = await check({ challenge_id: challenge, code });
    if (end === "in") {
      if (stays) keep(null);
      await done();
    }
    setBusy(false);
    if (end !== "in") fail(t(end === "refused" ? "signin.wrongCode" : "signin.unavailable"));
  };

  if (!sent) return (
    <form key="account" className="box" onSubmit={(e) => (e.preventDefault(), void askCode())}>
      <p className="soft">{t("signin.codeLede")}</p>
      {to.length > 1 && <SegmentedControl aria-label={t("signin.where")} value={platform} onValueChange={(p) => setPlatform(p as Platform)} items={to.map((p) => ({ value: p, label: t(`platform.${p}`) }))} />}
      <div className="field">
        <label htmlFor="acct">{t(platform === "signal" ? "signin.accountSignal" : "signin.accountWhatsapp")}</label>
        <input ref={field} id="acct" className="input" type="tel" autoComplete="tel" placeholder="+852 …" aria-describedby="acct-hint" value={account} onChange={(e) => setAccount(e.target.value)} required />
        <p id="acct-hint" className="small soft">{t("signin.country")}</p>
      </div>
      {error && <p className="note bad" role="alert">{error}</p>}
      <button className="b pri" disabled={busy}>{t("signin.sendCode")}</button>
      {leave && <button type="button" className="b q" onClick={leave}>{other}</button>}
    </form>
  );
  return (
    <form key="code" className="box" onSubmit={(e) => (e.preventDefault(), void checkCode(sent.challenge))}>
      <p id="code-sent" className="soft" role="status">{t("signin.codeSent", { platform: t(`platform.${sent.platform}`) })}</p>
      <div className="field">
        <label htmlFor="code">{t("signin.codeLabel")}</label>
        <input ref={field} id="code" className="input mono" inputMode="numeric" autoComplete="one-time-code" aria-describedby="code-sent" value={code} onChange={(e) => setCode(digits(e.target.value).replace(/\D/g, ""))} required />
      </div>
      {sampled && <p className="small soft">{t("sample.codeHint")}</p>}
      {error && <p className="note bad" role="alert">{error}</p>}
      <button className="b pri" disabled={busy}>{go}</button>
      {stays && <p className="small soft">{t("signin.stays")}</p>}
      <button type="button" className="b q" onClick={() => turn(null)}>{t("signin.again")}</button>
    </form>
  );
}
