import { SegmentedControl } from "glisse";
import { useState } from "react";
import { api } from "../api/client";
import { sampled } from "../api/demo";
import { t } from "../i18n";

type Platform = "signal" | "whatsapp";

/** Signs in with a code that Nora writes to an account she knows: which account, then the code. */
export function CodeSteps({ done, leave, go, other }: {
  /** Called once a session was opened, even if the form has been closed by then. The code is used, so the form waits for it. */
  done: () => void | Promise<void>;
  /** Left out where there is no other way to go. */
  leave: (() => void) | undefined; go: string; other: string;
}) {
  const [sent, setSent] = useState<{ challenge: string; platform: Platform } | null>(null);
  const [platform, setPlatform] = useState<Platform>("signal");
  const [account, setAccount] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const askCode = async () => {
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/code", { body: { platform, account } }).catch(() => null);
    setBusy(false);
    if (r?.data) setSent({ challenge: r.data.challenge_id, platform });
    else setError(t("signin.unavailable"));
  };
  const checkCode = async (challenge: string) => {
    setBusy(true);
    setError(null);
    const r = await api.POST("/v1/sign-in/session", { body: { challenge_id: challenge, code } }).catch(() => null);
    if (r?.data) await done();
    setBusy(false);
    if (r?.data) return;
    setError(!r || r.response.status === 503 ? t("signin.unavailable") : t("signin.wrongCode"));
  };

  if (!sent) return (
    <form className="box" onSubmit={(e) => (e.preventDefault(), void askCode())}>
      <p className="soft">{t("signin.codeLede")}</p>
      <SegmentedControl aria-label={t("signin.where")} value={platform} onValueChange={(p) => setPlatform(p as Platform)} items={(["signal", "whatsapp"] as const).map((p) => ({ value: p, label: t(`platform.${p}`) }))} />
      <div className="field">
        <label htmlFor="acct">{t(platform === "signal" ? "signin.accountSignal" : "signin.accountWhatsapp")}</label>
        <input id="acct" className="input" autoComplete="tel" value={account} onChange={(e) => setAccount(e.target.value)} required />
      </div>
      {error && <p className="note bad" role="alert">{error}</p>}
      <button className="b pri" disabled={busy}>{t("signin.sendCode")}</button>
      {leave && <button type="button" className="b q" onClick={leave}>{other}</button>}
    </form>
  );
  return (
    <form className="box" onSubmit={(e) => (e.preventDefault(), void checkCode(sent.challenge))}>
      <p className="soft">{t("signin.codeSent", { platform: t(`platform.${sent.platform}`) })}</p>
      <div className="field">
        <label htmlFor="code">{t("signin.codeLabel")}</label>
        <input id="code" className="input mono" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required />
      </div>
      {sampled && <p className="small soft">{t("sample.codeHint")}</p>}
      {error && <p className="note bad" role="alert">{error}</p>}
      <button className="b pri" disabled={busy}>{go}</button>
      <button type="button" className="b q" onClick={() => { setSent(null); setCode(""); setError(null); }}>{t("signin.again")}</button>
    </form>
  );
}
