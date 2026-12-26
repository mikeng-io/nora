import { useEffect, useState } from "react";
import type { Button } from "@portal/ui/button";
import { api } from "../api/client";
import { sampled } from "../api/demo";
import { t, type MessageKey } from "../i18n";
import { Brand } from "./Brand";
import { useGone } from "./Passkey";
import { begin, PROVIDERS, type ProviderName } from "./returned";

/** Those of the platforms she names whose own sign-in this app can come back from. */
export const providersOf = (named: string[] = []) => PROVIDERS.filter((p) => named.includes(p));

/** Leaves the app. The sample comes back at once, to its own page. */
export const leaving = { to: (url: string) => location.assign(url) };
const safe = (url: string) => URL.canParse(url) && (new URL(url).protocol === "https:" || (sampled && new URL(url).origin === location.origin));

/** Goes to the platform's own sign-in page. What fits its answer stays in this tab alone. */
export function Provider({ of, go, next, inside, again, small: Small, about }: { of: ProviderName; go: MessageKey; next?: string; inside?: boolean; again?: boolean; /** The set's button, from a page that has it: the sign-in page does without its code. */ small?: typeof Button; about?: string }) {
  const [busy, setBusy] = useState(false);
  const [away, setAway] = useState(false);
  // Back from there, the browser may show this page as it was left.
  useEffect(() => {
    const again = (e: PageTransitionEvent) => { if (e.persisted) setBusy(false); };
    addEventListener("pageshow", again);
    return () => removeEventListener("pageshow", again);
  }, []);
  const waiting = useGone();
  const leave = async () => {
    const gone = waiting();
    setBusy(true);
    setAway(false);
    const { data } = await api.POST("/v1/sign-in/provider", { body: { provider: of } }).catch(() => ({ data: undefined }));
    // They went on another way meanwhile, or somebody else is here.
    if (gone.aborted) return;
    if (data && safe(data.url)) {
      begin({ provider: of, ceremony: data.ceremony, next, ...(inside && { inside }), ...(again && { again }) });
      return leaving.to(data.url);
    }
    setBusy(false);
    setAway(true);
  };
  const press = { "aria-describedby": about, disabled: busy, onClick: () => void leave() }, says = t(go, { platform: t(`platform.${of}`) });
  return (
    <>
      {Small ? <Small variant="outline" size="sm" {...press}>{says}</Small> : <button type="button" className="b" {...press}><Brand of={of} />{says}</button>}
      {away && <p className={Small ? "small danger" : "note bad"} role="alert">{t("act.unreached")}</p>}
    </>
  );
}
