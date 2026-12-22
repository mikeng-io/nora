import { useState, type ReactNode } from "react";
import { SignedOut } from "../api/client";
import type { Done } from "../api/proposed";
import { t } from "../i18n";
import { askAgain, certain, session } from "./session";

const SAID = { refused: "act.refused", unreached: "act.unreached", unfinished: "act.unfinished" } as const;

/** Does what a person asked for, in their name, and says so when it was not done; one that got no answer may have been. */
export function useAct(): { act: (work: (person: string) => Promise<Done>) => Promise<boolean>; busy: boolean; failure: ReactNode } {
  const [state, setState] = useState<"idle" | "busy" | keyof typeof SAID>("idle");
  const act = async (work: (person: string) => Promise<Done>) => {
    setState("busy");
    const { person } = session.get();
    // Nothing is done in the name of somebody who may have left.
    const { outcome, reason } = await certain().then((sure): Done | Promise<Done> => (sure && person ? work(person) : { outcome: "unavailable" })).catch((e): Done => {
      if (e instanceof SignedOut) askAgain();
      return { outcome: "unavailable" };
    });
    setState(outcome === "complete" || reason === "left" ? "idle" : outcome === "unavailable" ? "unreached" : outcome === "incomplete" ? "unfinished" : "refused");
    return outcome === "complete";
  };
  return { act, busy: state === "busy", failure: state !== "idle" && state !== "busy" && <p className="small danger" role="alert">{t(SAID[state])}</p> };
}
