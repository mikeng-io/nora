import { useRef, useState } from "react";
import type { Done } from "../api/proposed";
import { useAct } from "../shell/act";

/** The presses of one part of the page. The same one again does nothing until it is answered, and what fails is said in that part. */
export function usePresses(failed?: () => void) {
  const { act, failure } = useAct({ list_full: "music.full", no_such_song: "music.unplayable" });
  const asked = useRef(new Set<string>());
  const [, redraw] = useState(0);
  const busy = (key: string) => asked.current.has(key);
  const press = async (key: string, work: () => Promise<Done>) => {
    if (busy(key)) return false;
    asked.current.add(key);
    redraw((n) => n + 1);
    const done = await act(work);
    asked.current.delete(key);
    redraw((n) => n + 1);
    if (!done) failed?.();
    return done;
  };
  return { press, busy, failure };
}
