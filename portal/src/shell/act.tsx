import { useState, type ReactNode } from "react";
import type { Act } from "../api/proposed";
import { t } from "../i18n";
import { certain } from "./session";

/** Does what a person asked for and says so when it was not done; one that got no answer may have been. */
export function useAct(): { act: (work: () => Promise<Act>) => Promise<boolean>; busy: boolean; failure: ReactNode } {
  const [state, setState] = useState<"idle" | "busy" | "refused" | "unreached">("idle");
  const act = async (work: () => Promise<Act>) => {
    setState("busy");
    // Nothing is done in the name of somebody who may have left.
    const { outcome } = await certain().then((sure): Act | Promise<Act> => (sure ? work() : { outcome: "unavailable" })).catch((): Act => ({ outcome: "unavailable" }));
    setState(outcome === "complete" ? "idle" : outcome === "unavailable" ? "unreached" : "refused");
    return outcome === "complete";
  };
  const failed = state === "refused" || state === "unreached";
  return { act, busy: state === "busy", failure: failed && <p className="small danger" role="alert">{t(`act.${state}`)}</p> };
}
