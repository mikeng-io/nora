import { useInfiniteQuery } from "@tanstack/react-query";
import { useRef } from "react";
import type { AnswerStep, PortalLine } from "../api/messages";
import { q } from "../api/queries";
import { useOffline } from "../shell/online";

export type Step = AnswerStep | "taken" | "working" | "noModel";
/** `of` is the message whose answer it is. */
export type Doing = { step: Step; of: string };

/** What she is at, of all the answers still owed: the step she is on, or that she is on one where no word fits, or that she has them and is on none yet, or can be on none because nobody gave her a model. */
export function doing(lines: Pick<PortalLine, "id" | "answer" | "step" | "waitsFor">[]): Doing | null {
  const on = lines.findLast((l) => l.answer === "working"), waits = lines.find((l) => l.answer === "waiting");
  return on ? { step: on.step ?? "working", of: on.id } : waits ? { step: waits.waitsFor === "model" ? "noModel" : "taken", of: waits.id } : null;
}

/** What she is at now. While the newest lines cannot be read, that is not known. */
export function useProgress(): Doing | null {
  const { data, isFetching, isRefetchError } = useInfiniteQuery(q.portalLines), offline = useOffline();
  // While it is read again, only what became of the last read counts. That earlier lines could not be read says nothing of now.
  const failed = useRef(false);
  if (!isFetching) failed.current = isRefetchError;
  return failed.current || offline ? null : doing(data?.pages[0]?.payload?.lines ?? []);
}
