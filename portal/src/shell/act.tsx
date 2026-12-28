import { useState, type ReactNode } from "react";
import { SignedOut } from "../api/client";
import type { Done } from "../api/proposed";
import { t, type MessageKey } from "../i18n";
import { askAgain, certain, session } from "./session";

const SAID = { denied: "act.refused", rejected: "act.refused", unavailable: "act.unreached", incomplete: "act.unfinished" } as const;

/** Does what a person asked for, in their name, and says so when it was not done; one that got no answer may have been.
    `why` holds the page's own sentences, by the reason that Nora gives. */
export function useAct(why: Partial<Record<string, MessageKey>> = {}): { act: (work: (person: string) => Promise<Done>) => Promise<boolean>; busy: boolean; failure: ReactNode; /** Lets go of what was said. */ forget: () => void } {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<MessageKey | null>(null);
  const act = async (work: (person: string) => Promise<Done>) => {
    setBusy(true);
    setFailed(null);
    const { person } = session.get();
    // Nothing is done in the name of somebody who may have left.
    const { outcome, reason } = await certain().then((sure): Done | Promise<Done> => (sure && person ? work(person) : { outcome: "unavailable" })).catch((e): Done => {
      if (e instanceof SignedOut) askAgain();
      return { outcome: "unavailable" };
    });
    setBusy(false);
    setFailed(outcome === "complete" || reason === "left" ? null : ((reason && why[reason]) || SAID[outcome]));
    return outcome === "complete";
  };
  return { act, busy, forget: () => setFailed(null), failure: failed && <p className="small danger" role="alert">{t(failed)}</p> };
}
