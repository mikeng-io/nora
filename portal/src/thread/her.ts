import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { q } from "../api/queries";
import { useProgress } from "../conversation/progress";
import { useNow } from "../now";
import { useLater } from "../shell/calm";
import { herState, type HerState } from "../status/vitals";
import { moodOf, stirred, type Mood } from "./mood";

/** How Nora is, in a word and as her rosette shows it; null until that was read. Both are told from the same, so neither says other than the other. */
export function useHer(): { state: HerState | null; mood: Mood } {
  // Whoever only shows her does not ask anew by coming on the page: where she is drawn because no answer came, that would go round without end.
  const read = useQuery({ ...q.health, retryOnMount: false, ...useLater() }), now = useNow(), step = useProgress()?.step ?? null, by = stirred.use();
  // While a read that failed is made again, she is as she was told before.
  const last = useRef<HerState | null>(null), state = (last.current = herState(read, now) ?? last.current), mood = moodOf(state, step, by);
  return { state: mood === "speaking" || mood === "thinking" ? "awake" : state, mood };
}
