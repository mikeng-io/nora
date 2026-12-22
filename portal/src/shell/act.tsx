import { useState, type ReactNode } from "react";
import { SignedOut } from "../api/client";
import type { Act } from "../api/proposed";
import { t } from "../i18n";
import { askAgain, certain, session } from "./session";

/** Does what a person asked for, in their name, and says so when it was not done; one that got no answer may have been. */
export function useAct(): { act: (work: (person: string) => Promise<Act>) => Promise<boolean>; busy: boolean; failure: ReactNode } {
  const [state, setState] = useState<"idle" | "busy" | "refused" | "unreached">("idle");
  const act = async (work: (person: string) => Promise<Act>) => {
    setState("busy");
    const { person } = session.get();
    // Nothing is done in the name of somebody who may have left.
    const { outcome } = await certain().then((sure): Act | Promise<Act> => (sure && person ? work(person) : { outcome: "unavailable" })).catch((e): Act => {
      if (e instanceof SignedOut) askAgain();
      return { outcome: "unavailable" };
    });
    setState(outcome === "complete" ? "idle" : outcome === "unavailable" ? "unreached" : "refused");
    return outcome === "complete";
  };
  const failed = state === "refused" || state === "unreached";
  return { act, busy: state === "busy", failure: failed && <p className="small danger" role="alert">{t(`act.${state}`)}</p> };
}
