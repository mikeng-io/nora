import { useState, type ReactNode } from "react";
import type { Act } from "../api/proposed";
import { t } from "../i18n";

/** Does what a person asked for and says so when it was not done; one that got no answer may have been. */
export function useAct(): { act: (work: () => Promise<Act>) => Promise<boolean>; busy: boolean; failure: ReactNode } {
  const [state, setState] = useState<"idle" | "busy" | "refused" | "unreached">("idle");
  const act = async (work: () => Promise<Act>) => {
    setState("busy");
    const { outcome } = await work().catch((): Act => ({ outcome: "unavailable" }));
    setState(outcome === "complete" ? "idle" : outcome === "unavailable" ? "unreached" : "refused");
    return outcome === "complete";
  };
  const failed = state === "refused" || state === "unreached";
  return { act, busy: state === "busy", failure: failed && <p className="small danger" role="alert">{t(`act.${state}`)}</p> };
}
