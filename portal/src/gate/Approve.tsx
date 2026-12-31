import { useId, useRef, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { handOver, needsProof, SignedOut } from "../api/client";
import type { Act } from "../api/types";
import { t } from "../i18n";
import { ProofAsked, withProof } from "../shell/proof";
import { mayDo } from "../you/may";

/** A client that waits for the person's word: by which grant it asks, which it cannot choose to hide, what it calls itself, where it has the answers sent and
    what it asks to do. `kinds` is null for all of theirs. */
export type Waiting = { client: { id: string; name: string }; client_class: "command_line" | "mcp"; return_host: string | null; kinds: string[] | null };
/** What Nora said of it; null where she says anything that this page does not know how to put to somebody. */
export function waitingOf(said: unknown): Waiting | null {
  const { client, client_class: of, return_host: host, kinds } = (said ?? {}) as Partial<Waiting>;
  if (typeof client?.id !== "string" || typeof client.name !== "string" || (kinds !== null && !Array.isArray(kinds))) return null;
  // An outside model never has everything, and always says where it is.
  return of === "command_line" || (of === "mcp" && kinds && typeof host === "string") ? said as Waiting : null;
}

/** The most of a claimed name that is shown: a longer one could carry a sentence of its own into the question. */
const LONGEST_NAME = 64;
const shortly = (name: string) => {
  const letters = Array.from(name.trim());
  return letters.length > LONGEST_NAME ? `${letters.slice(0, LONGEST_NAME - 1).join("")}…` : letters.join("");
};

/** Whether somebody lets a client act for them. It says first what follows from that, and what nobody checked. */
export function Approve({ asked, challenge, onward, signIn }: { asked: Waiting; challenge: string; onward: (to: unknown) => boolean; signIn: () => void }) {
  const [end, setEnd] = useState<Act["outcome"] | null>(null), [busy, setBusy] = useState(false);
  const { client, client_class: of, return_host: host, kinds } = asked;
  const answer = async (approve: boolean) => {
    setBusy(true);
    setEnd(null);
    try {
      const { outcome } = await withProof(async (): Promise<Act> => {
        const { status, to, said } = await handOver("decision", { challenge, client_id: client.id, approve, ...(kinds && { kinds }) });
        if (status === 401) throw new SignedOut();
        return needsProof(said) ?? { outcome: onward(to) ? "complete" : status === 403 || status === 400 ? "rejected" : "unavailable" };
      });
      // Whoever leaves the question of who they are has said nothing yet.
      setEnd(outcome === "denied" ? null : outcome);
      if (outcome !== "complete") setBusy(false);
    } catch {
      signIn();
    }
  };
  return (
    <>
      <h1 style={{ fontSize: 22 }}>{t(`approve.title.${of}`)}</h1>
      <ul className="list">
        <Fact what={<>{client.name.trim() ? <bdi>{t("you.clientNamed", { name: shortly(client.name) })}</bdi> : t("approve.nameless")}</>} note={t("approve.unchecked")} />
        {host !== null && <Fact what={t("approve.sentTo", { host })} note={t("approve.sentNote")} />}
        <Fact what={kinds ? mayDo(kinds) : t("approve.all")} note={t("approve.lede")} />
      </ul>
      <p className="note bad">{t(`approve.warning.${of}`)}</p>
      {(end === "rejected" || end === "unavailable") && <p className="note" role="alert">{t(end === "rejected" ? "handon.refused" : "handon.away")}</p>}
      {end !== "rejected" && <>
        <Button size="lg" disabled={busy} onClick={() => void answer(true)}>{t("approve.yes")}</Button>
        <Button variant="outline" size="lg" disabled={busy} onClick={() => void answer(false)}>{t("approve.no")}</Button>
      </>}
      <ProofAsked />
    </>
  );
}
const Fact = ({ what, note }: { what: ReactNode; note: string }) => <li><div className="li"><div><b>{what}</b><div className="small soft">{note}</div></div></div></li>;

/** Takes the code that the person's own terminal shows, as it stands there: capitals count. One that somebody else sent them is never to be typed. */
export function TerminalCode({ challenge, onward, signIn }: { challenge: string; onward: (to: unknown) => boolean; signIn: () => void }) {
  const [code, setCode] = useState(""), [end, setEnd] = useState<"wrong" | "away" | null>(null), [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null), id = useId();
  const send = async () => {
    setBusy(true);
    setEnd(null);
    const { status, to } = await handOver("code", { challenge, user_code: code.trim() });
    if (status === 401) return signIn();
    if (onward(to)) return;
    setBusy(false);
    setEnd(status === 403 || status === 400 ? "wrong" : "away");
    field.current?.focus();
    field.current?.select();
  };
  return (
    <form className="box" onSubmit={(e) => (e.preventDefault(), void send())}>
      <h1 style={{ fontSize: 22 }}>{t("approve.title.command_line")}</h1>
      <div className="field">
        <label htmlFor={id}>{t("approve.code")}</label>
        <Input ref={field} id={id} className="mono" autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} maxLength={64} aria-describedby={`${id}-own`} value={code} onChange={(e) => setCode(e.target.value.normalize("NFKC"))} required />
      </div>
      <p id={`${id}-own`} className="small soft">{t("approve.codeOwn")}</p>
      {end && <p className="note bad" role="alert">{t(end === "wrong" ? "signin.wrongCode" : "handon.away")}</p>}
      <Button type="submit" size="lg" disabled={busy}>{t("approve.go")}</Button>
    </form>
  );
}
