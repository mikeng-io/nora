import { Link, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { handOver } from "../api/client";
import { t } from "../i18n";
import { signedOut } from "../shell/session";
import { Waiting } from "../shell/states";
import { wanted } from "./way";

/** What the issuer asks through the browser, and under which name its question stands in the address. */
const ASKED = { login: "login_challenge", consent: "consent_challenge" } as const;
/** Leaves for the issuer again. This page is no place to come back to, so it leaves nothing in the history. */
export const onward = { to: (url: string) => location.replace(url) };
/** Whether the app is shown inside the portal, and this page is in its frame. No other page of the portal ever opens in there. */
const framed = () => window.parent !== window;
/** Nora gives a way on only to her own issuer, whichever address that has. So this follows her answer, and nothing that is no page at all. */
const leads = (url: unknown): url is string => typeof url === "string" && URL.canParse(url) && /^https?:$/.test(new URL(url).protocol);

/** A page of the way into an app that somebody enters as who they are here: it hands Nora what the issuer asks, and goes on by itself. Whoever is
    not signed in signs in first and comes back to it. What the address says is never shown, for anybody can write that. */
export function HandOn({ step, search }: { step: string; search: Record<string, unknown> }) {
  const router = useRouter(), said = useRef<HTMLParagraphElement>(null);
  const of = step === "login" || step === "consent" ? step : null, challenge = of && search[ASKED[of]];
  const [end, setEnd] = useState<"refused" | "away" | null>(typeof challenge === "string" && challenge ? null : "refused");
  const hand = useCallback(async () => {
    if (!of || typeof challenge !== "string" || !challenge) return;
    setEnd(null);
    const { status, to } = await handOver(of, challenge);
    // The portal around it hears of that as every open page of the device does, asks Nora, and leads to the sign-in page itself.
    if (status === 401 && framed()) return signedOut(true);
    if (status === 401) return void router.navigate({ to: "/sign-in", search: { next: wanted(location.href) }, replace: true });
    if (leads(to)) return onward.to(to);
    // What she would have to be asked for first, as for a client of theirs, has no page here.
    setEnd(status === 200 || status === 403 || status === 400 ? "refused" : "away");
  }, [of, challenge, router]);
  const asked = useRef<unknown>(null);
  useEffect(() => {
    if (asked.current === challenge) return;
    asked.current = challenge;
    void hand();
  }, [challenge, hand]);
  useEffect(() => { if (end) said.current?.focus(); }, [end]);
  return (
    <main className="gate asking">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        {end ? <p ref={said} tabIndex={-1} className="note" role="status">{t(`handon.${end}`)}</p> : <><p className="soft" role="status">{t("handon.going")}</p><Waiting /></>}
        {end === "away" && <button className="b pri" onClick={() => void hand()}>{t("lost.again")}</button>}
        {end && !framed() && <p className="small soft" style={{ textAlign: "center" }}><Link to="/">{t("approve.back")}</Link></p>}
      </div>
    </main>
  );
}
