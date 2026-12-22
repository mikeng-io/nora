import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import type { PortalLine } from "../api/messages";
import type { Progress } from "../api/proposed";
import { q } from "../api/queries";

export type Step = NonNullable<Progress>["step"] | "taken" | "working";

/** Where the answers still owed stand, all together: she is on one, or has them and is not on any yet. */
export function owed(lines: Pick<PortalLine, "answer">[]): "working" | "taken" | null {
  const stands = (state: PortalLine["answer"]) => lines.some((l) => l.answer === state);
  return stands("working") ? "working" : stands("waiting") ? "taken" : null;
}

/** Which step she is at, or, where that is not said, whether she is on what was said to her. */
export function useProgress(): Step | null {
  const step = useQuery(q.progress).data?.payload?.step ?? null;
  const { data } = useInfiniteQuery(q.portalLines);
  return step ?? owed(data?.pages.flatMap((page) => page.payload?.lines ?? []) ?? []);
}
