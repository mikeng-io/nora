import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { api } from "../api/client";
import { sampled } from "../api/demo";
import { q } from "../api/queries";
import { t } from "../i18n";
import { OneOf } from "../shell/OneOf";
import { Waiting } from "../shell/states";
import { attempt } from "../shell/store";
import type { End } from "./Passkey";
import type { Phone } from "./PhoneField";

/** It brings the numbers of every country with it, so it comes only once a code is asked for. */
const PhoneField = lazy(() => import("./PhoneField"));

const PLATFORMS = ["signal", "whatsapp"] as const;
type Platform = (typeof PLATFORMS)[number];
/** Those of the places she names, which are the ones that work now, where a code can be sent from here. */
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

/** What a Chinese keyboard writes wide, as the plain digits it stands for. */
const digits = (typed: string) => typed.normalize("NFKC").replace(/\D/g, "");

/** A code that Nora writes to an account she knows: which account, then the code. `check` is what it is good for. */
export function CodeSteps({ to, without, check, done, leave, go, other, stays = false }: {
  to: Platform[];
  /** What stands in the place of the first step while no code can be sent. One that was sent already is still good. */
  without: ReactNode;
  check: (shown: { challenge_id: string; code: string }) => Promise<End>;
  /** Called once the code was taken, even if the form has been closed by then. The code is used, so the form waits for it. */
  done: () => void | Promise<void>;
  /** Left out where there is no other way to go. */
  leave?: () => void; go: string; other?: string;
  /** Whether it is a page of its own, which goes on after a reload. */
  stays?: boolean;
}) {
  const [sent, setSent] = useState(stays ? kept : null);
  const [chosen, setPlatform] = useState<Platform | null>(null);
  const [phone, setPhone] = useState<Phone | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null), client = useQueryClient();
  const platform = to.find((p) => p === chosen) ?? to[0];
  const step = useRef(sent);
  // The next field takes the focus, and says by itself what it waits for. A page that opens leaves it alone.
  useEffect(() => {
    if (step.current !== sent) field.current?.focus();
    step.current = sent;
  }, [sent]);

  // What failed before all of them were gone says nothing of now.
  useEffect(() => { if (!to.length) setError(null); }, [to.length]);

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

  const askCode = async (platform: Platform) => {
    if (!phone?.text) return field.current?.focus();
    if (!phone.sent) return fail(t("phone.cannot", { country: phone.named }));
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/code", { body: { platform, account: phone.sent } }).catch(() => null);
    setBusy(false);
    if (r?.data) return turn({ challenge: r.data.challenge_id, platform, at: Date.now() });
    fail(r?.response.status === 503 ? t("signin.cannotSend", { platform: t(`platform.${platform}`) }) : t("act.unreached"));
    // It may have stopped working since the page asked where codes can go.
    await client.invalidateQueries({ queryKey: q.ways.queryKey });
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

  if (!sent && !platform) return (without || leave) && (
    <div key="without" className="box">
      {without}
      {leave && <Button variant="ghost" size="lg" onClick={leave}>{other}</Button>}
    </div>
  );
  if (!sent) return (
    <form key="account" className="box" onSubmit={(e) => (e.preventDefault(), void askCode(platform!))}>
      <p className="soft">{t("signin.codeLede")}</p>
      {to.length > 1 && <OneOf label={t("signin.where")} value={platform!} onChoose={setPlatform} items={to.map((p) => ({ value: p, label: t(`platform.${p}`) }))} />}
      <div className="field">
        <label htmlFor="acct">{t(platform === "signal" ? "signin.accountSignal" : "signin.accountWhatsapp")}</label>
        <Suspense fallback={<Waiting many={1} />}><PhoneField id="acct" field={field} value={phone} onChange={(next) => { if (next.text !== phone?.text || next.country !== phone.country) setError(null); setPhone(next); }} /></Suspense>
      </div>
      {error && <p className="note bad" role="alert">{error}</p>}
      <Button type="submit" size="lg" disabled={busy}>{t("signin.sendCode")}</Button>
      {leave && <Button variant="ghost" size="lg" onClick={leave}>{other}</Button>}
    </form>
  );
  return (
    <form key="code" className="box" onSubmit={(e) => (e.preventDefault(), void checkCode(sent.challenge))}>
      <p id="code-sent" className="soft" role="status">{t("signin.codeSent", { platform: t(`platform.${sent.platform}`) })}</p>
      <div className="field">
        <label htmlFor="code">{t("signin.codeLabel")}</label>
        <Input ref={field} id="code" className="mono" inputMode="numeric" autoComplete="one-time-code" aria-describedby="code-sent" value={code} onChange={(e) => setCode(digits(e.target.value))} required />
      </div>
      <p className="small soft">{t("signin.noneCame")}</p>
      {sampled && <p className="small soft">{t("sample.codeHint")}</p>}
      {error && <p className="note bad" role="alert">{error}</p>}
      <Button type="submit" size="lg" disabled={busy}>{go}</Button>
      {stays && <p className="small soft">{t("signin.stays")}</p>}
      <Button variant="ghost" size="lg" onClick={() => turn(null)}>{t("signin.again")}</Button>
    </form>
  );
}
