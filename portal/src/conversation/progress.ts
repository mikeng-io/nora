import { useInfiniteQuery } from "@tanstack/react-query";
import type { AnswerStep, PortalLine } from "../api/messages";
import { q } from "../api/queries";
import { useOffline } from "../shell/online";

export type Step = AnswerStep | "taken" | "working";

/** What she is at, of all the answers still owed: the step she is on, or that she is on one where no word fits, or that she has them and is on none yet. */
export function doing(lines: Pick<PortalLine, "answer" | "step">[]): Step | null {
  const on = lines.findLast((l) => l.answer === "working");
  return on ? on.step ?? "working" : lines.some((l) => l.answer === "waiting") ? "taken" : null;
}

/** What she is at now. While that cannot be read, it is not known. */
export function useProgress(): Step | null {
  const { data, isError } = useInfiniteQuery(q.portalLines), offline = useOffline();
  return isError || offline ? null : doing(data?.pages[0]?.payload?.lines ?? []);
}
