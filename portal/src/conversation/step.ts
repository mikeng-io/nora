import { useRouter } from "@tanstack/react-router";
import { useEffect } from "react";
import { talk, WIDE } from "./state";

declare module "@tanstack/react-router" {
  /** Set on the step of the browser's history at which the conversation lies over the page. */
  interface HistoryState { talk?: true }
}

/** Over the page the open conversation is a step of its own in the browser's history, so Back closes it, and so does going anywhere else. */
export function useStep() {
  const { history } = useRouter();
  useEffect(() => {
    const beside = matchMedia(WIDE), stepped = () => !!history.location.state.talk, over = () => !beside.matches;
    // Beside the page there is nothing for Back to close.
    const widened = () => { if (beside.matches && stepped()) history.back(); };
    beside.addEventListener("change", widened);
    let at = history.location.pathname;
    // A step that a reload left behind has nothing to close.
    if (stepped() && !talk.open.get()) history.back();
    const off = [
      talk.open.subscribe(() => {
        if (talk.open.get() === stepped()) return;
        if (!talk.open.get()) history.back();
        else if (over()) history.push(history.location.href, { talk: true });
      }),
      history.subscribe(({ location, action }) => {
        const same = location.pathname === at;
        at = location.pathname;
        if (!over()) return;
        // The page under it put its own address right, and nobody went anywhere.
        if (action.type === "REPLACE" && talk.open.get() && !stepped() && same) return history.replace(location.href, { ...location.state, talk: true });
        talk.open.set(stepped());
      }),
    ];
    return () => { beside.removeEventListener("change", widened); off.forEach((stop) => stop()); };
  }, [history]);
}
