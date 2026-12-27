import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { change, type Came, type Told } from "../api/change";
import type { Asked } from "../api/panel";
import { withProof } from "../shell/proof";
import { useActHere } from "../you/keyboard";
import { p, type Word } from "./words";

/** Why Nora did not do it, where that is the same wherever it was asked. */
const WHY: Partial<Record<string, Word>> = {
  at_host: "why.at_host", stale_revision: "why.stale_revision", not_allowed: "why.not_allowed", no_such_setting: "why.gone", no_such_resource: "why.gone", operation_conflict: "why.stale_revision", lapsed: "why.lapsed", waiting: "why.waiting",
};
export type Refused = Told & { reason: string };

/** Changes something of Nora's after fresh proof, says what she said against it, and reads all of it again whatever the answer was. `own` says a reason better where a page can, or takes it on itself with `null`. */
export function useChange(own: (refused: Refused) => ReactNode | undefined = () => undefined) {
  const client = useQueryClient(), { act, busy, failure } = useActHere(), [refused, setRefused] = useState<ReactNode>(null);
  const ask = async (asked: Parameters<typeof change>[1]): Promise<Came | null> => {
    let came: Came | null = null;
    setRefused(null);
    await act(async (person) => {
      came = await withProof(() => change(person, asked));
      const { reason, payload } = came as Came;
      if (!reason || came.outcome !== "rejected") return came;
      const said = own({ ...payload, reason });
      const text = said === undefined ? WHY[reason] && p(WHY[reason]) : said;
      if (text === undefined) return came;
      setRefused(text);
      // It is said here, and not once more in general words.
      return { outcome: "denied", reason: "left" };
    }).finally(() => client.invalidateQueries({ queryKey: ["managed"] }));
    return came;
  };
  return { ask, busy, /** Forgets what was said of the last one. */ forget: () => setRefused(null), failure: refused ? <p className="small danger" role="alert">{refused}</p> : failure };
}
export type { Asked };
