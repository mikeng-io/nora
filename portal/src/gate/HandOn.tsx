import { Link, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { handOver } from "../api/client";
import { t } from "../i18n";
import { Waiting } from "../shell/states";
import { Approve, TerminalCode, waitingOf, type Waiting as Client } from "./Approve";
import { wanted } from "./way";

/** What the issuer asks through the browser, and under which name its question stands in the address. */
const ASKED = { login: "login_challenge", consent: "consent_challenge", code: "device_challenge" } as const;
/** Leaves for the issuer again. This page is no place to come back to, so it leaves nothing in the history. */
export const onward = { to: (url: string) => location.replace(url) };
/** Nora gives a way on only to her own issuer, whichever address that has. So this follows her answer, and nothing that is no page at all. */
const leads = (url: unknown): url is string => typeof url === "string" && URL.canParse(url) && /^https?:$/.test(new URL(url).protocol);

/** A page of the way into an app that somebody enters as who they are here: it hands Nora what the issuer asks, and goes on by itself. A client that would
    act for them waits here for their word, and a terminal for its code. Whoever is not signed in signs in first and comes back to it. What the address says is
    never shown, for anybody can write that. */
export function HandOn({ step, search }: { step: string; search: Record<string, unknown> }) {
  const router = useRouter(), said = useRef<HTMLParagraphElement>(null);
  const of = step === "login" || step === "consent" || step === "code" ? step : null, challenge = of && search[ASKED[of]];
  const [end, setEnd] = useState<"refused" | "away" | null>(typeof challenge === "string" && challenge ? null : "refused"), [client, setClient] = useState<Client | null>(null);
  const signIn = useCallback(() => void router.navigate({ to: "/sign-in", search: { next: wanted(location.href) }, replace: true }), [router]);
  const goesOn = (to: unknown) => leads(to) && (onward.to(to), true);
  const hand = useCallback(async () => {
    // Of a code there is nothing to ask before it is typed.
    if (!of || of === "code" || typeof challenge !== "string" || !challenge) return;
    setEnd(null);
    const { status, to, said } = await handOver(of, { challenge });
    if (status === 401) return signIn();
    if (leads(to)) return onward.to(to);
    const waits = status === 200 && of === "consent" ? waitingOf(said) : null;
    if (waits) return setClient(waits);
    setEnd(status === 200 || status === 403 || status === 400 ? "refused" : "away");
  }, [of, challenge, signIn]);
  const asked = useRef<unknown>(null);
  useEffect(() => {
    if (asked.current === challenge) return;
    asked.current = challenge;
    void hand();
  }, [challenge, hand]);
  useEffect(() => { if (end) said.current?.focus(); }, [end]);
  const given = typeof challenge === "string" ? challenge : "", asks = client ? <Approve asked={client} challenge={given} onward={goesOn} signIn={signIn} /> : of === "code" && given ? <TerminalCode challenge={given} onward={goesOn} signIn={signIn} />
    // Where the issuer sends the browser once a terminal was let in.
    : step === "approved" ? <h1 style={{ fontSize: 22 }}>{t("approve.done")}</h1> : null;
  if (asks) return (
    <main className="gate">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        {asks}
        <p className="small soft" style={{ textAlign: "center" }}><Link to="/">{t("approve.back")}</Link></p>
      </div>
    </main>
  );
  return (
    <main className="gate asking">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        <h1 style={{ fontSize: 22 }}>{t("signin.go")}</h1>
        {end ? <p ref={said} tabIndex={-1} className="note" role="status">{t(`handon.${end}`)}</p> : <><p className="soft" role="status">{t("handon.going")}</p><Waiting /></>}
        {end === "away" && <button className="b pri" onClick={() => void hand()}>{t("lost.again")}</button>}
        {end && <p className="small soft" style={{ textAlign: "center" }}><Link to="/">{t("approve.back")}</Link></p>}
      </div>
    </main>
  );
}
