import { useRef, useState } from "react";
import type { Done } from "../api/proposed";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";

/** A refusal whose reason the person can do something about. */
const WHY: Partial<Record<string, MessageKey>> = { list_full: "music.full", no_such_song: "music.noSong" };

/** The presses of one part of the page. The same one again does nothing until it is answered, and what fails is said in that part. */
export function usePresses(failed?: () => void) {
  const { act, failure } = useAct();
  const asked = useRef(new Set<string>());
  const [, redraw] = useState(0);
  const [why, setWhy] = useState<MessageKey>();
  const busy = (key: string) => asked.current.has(key);
  const press = async (key: string, work: () => Promise<Done>) => {
    if (busy(key)) return false;
    asked.current.add(key);
    redraw((n) => n + 1);
    setWhy(undefined);
    const done = await act(async () => {
      const answer = await work();
      setWhy(WHY[answer.reason ?? ""]);
      return answer;
    });
    asked.current.delete(key);
    redraw((n) => n + 1);
    if (!done) failed?.();
    return done;
  };
  return { press, busy, failure: failure && why ? <p className="small danger" role="alert">{t(why)}</p> : failure };
}
