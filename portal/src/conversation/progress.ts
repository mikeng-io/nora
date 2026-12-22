import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { Progress } from "../api/proposed";
import { q } from "../api/queries";

export type Step = NonNullable<Progress>["step"] | "taken";
/** How long a message may stand without an answer before the page stops saying that she has it. */
const PATIENCE = 3 * 60_000;

/** How long the last thing said has still to wait for an answer, by Nora's own clock and not the device's. */
export function owed(last: { from: string; at: string } | undefined, when: string, since: number): number {
  return last?.from === "person" ? Math.max(0, PATIENCE - (Date.parse(when) + since - Date.parse(last.at))) : 0;
}

/** Which step she is at. Where she does not say, a message of theirs that she has not answered is one she has. */
export function useProgress(): Step | null {
  const step = useQuery(q.progress).data?.payload?.step ?? null;
  const { data, dataUpdatedAt } = useInfiniteQuery(q.portalLines);
  const left = data ? owed(data.pages[0]?.payload?.lines.at(-1), data.pages.at(-1)!.when, Date.now() - dataUpdatedAt) : 0;
  const [, look] = useState(0);
  useEffect(() => {
    if (!left) return;
    const timer = setTimeout(() => look((n) => n + 1), left + 50);
    return () => clearTimeout(timer);
  }, [left]);
  return step ?? (left ? "taken" : null);
}
