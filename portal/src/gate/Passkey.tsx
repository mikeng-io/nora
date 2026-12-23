import { KeyRound } from "lucide-react";
import { useState } from "react";
import type { Schemas } from "../api/client";
import { t, type MessageKey } from "../i18n";
import { showPasskey, type Without } from "./webauthn";

/** What a step came to: what was shown is taken, is not, or nobody could say. */
export type End = "in" | "refused" | "away";

/** Shows one of their passkeys and has Nora check it. Closing the browser's window is a choice of theirs, so it is told calmly. */
export function Passkey({ go, check, done }: { go: MessageKey; check: (shown: Schemas["sign_in.passkey-session.request"]) => Promise<End>; done: () => void | Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [came, setCame] = useState<Without | Exclude<End, "in"> | null>(null);
  const show = async () => {
    setBusy(true);
    setCame(null);
    const shown = await showPasskey(), end = typeof shown === "string" ? shown : await check(shown);
    if (end === "in") await done();
    setBusy(false);
    setCame(end === "in" ? null : end);
  };
  return (
    <>
      <button type="button" className="b pri" disabled={busy} onClick={() => void show()}><KeyRound className="i" aria-hidden="true" />{t(busy ? "proof.waits" : go)}</button>
      <Came to={came} />
    </>
  );
}

const SAID = { left: "passkey.left", known: "passkey.known", cannot: "passkey.cannot", refused: "passkey.refused", away: "act.unreached" } as const;
export function Came({ to }: { to: keyof typeof SAID | null }) {
  return to && (to === "left" ? <p className="small soft" role="status">{t(SAID[to])}</p> : <p className="note bad" role="alert">{t(SAID[to])}</p>);
}
