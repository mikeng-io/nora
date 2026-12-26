import { useId, useRef, useState } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { sampled } from "../api/demo";
import { t } from "../i18n";
import type { End } from "./Passkey";

/** The six digits that their authenticator app shows now; or with `host`, the code that whoever runs Nora told them. A Chinese keyboard may write either wide. */
export function AppCode({ go, check, done, host = false }: { go: string; host?: boolean; check: (code: string) => Promise<End | "left">; done: () => void | Promise<void> }) {
  const [code, setCode] = useState("");
  const [end, setEnd] = useState<End | "left">("in");
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null), id = useId();
  const send = async () => {
    setBusy(true);
    setEnd("in");
    const came = await check(code);
    if (came === "in") await done();
    setBusy(false);
    setEnd(came);
    if (came !== "in") { field.current?.focus(); field.current?.select(); }
  };
  return (
    <form onSubmit={(e) => (e.preventDefault(), void send())}>
      <div className="field">
        <label htmlFor={id}>{t(host ? "hostcode.label" : "appcode.label")}</label>
        {host ? <Input ref={field} id={id} className="mono" autoComplete="off" autoCapitalize="characters" spellCheck={false} maxLength={16} value={code} onChange={(e) => setCode(e.target.value.normalize("NFKC").toUpperCase())} required />
          : <Input ref={field} id={id} className="mono" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value.normalize("NFKC").replace(/\D/g, "").slice(0, 6))} required pattern="\d{6}" title={t("appcode.six")} />}
      </div>
      {sampled && !host && <p className="small soft">{t("sample.codeHint")}</p>}
      {(end === "refused" || end === "away") && <p className="note bad" role="alert">{t(end === "refused" ? (host ? "hostcode.wrong" : "appcode.wrong") : "act.unreached")}</p>}
      <Button type="submit" size="lg" disabled={busy}>{go}</Button>
    </form>
  );
}
