import { useBlocker, useNavigate } from "@tanstack/react-router";
import { useLayoutEffect, useRef, useState } from "react";
import { useView } from "./view";

/** Marks the step of the browser that opened something over the page. */
const STEP = "over";
/** Whether the step back that closes it is on its way: closed twice at once, as by a key that both the form and the window hear, the second would leave the page. */
let leaving = false;

export type Sheet = {
  /** What is open over the page, by its id. */ open: string | undefined; to: (id: string) => void;
  /** Whether something of it is on its way. */ held: boolean;
  /** Closes it, but not while it is held. */ close: () => void; /** Closes it because what was asked there is done. */ done: () => void;
};
/** What of a page is open over it on a phone, by its id in the address. Opening it is a step of its own, so the way back closes it and the page is as it was.
    It is closed in one way: the address no longer has it. The cross, a swipe, a key, a press beside it and a button in it take that step back, as the browser's own does. So what was begun there and not saved is forgotten here, by `drop`, whatever closed it. While something of it is on its way (`held`) none of them takes that step, for the answer is told there.
    `only`: the one that whoever asks has a state for, where each has its own. `first`: what the page's own address opens, until it is closed. */
export function useOver({ only, first, held = false, drop }: { only?: string; first?: string | undefined; held?: boolean; drop?: () => void } = {}): Sheet {
  const [{ over }] = useView(), go = useNavigate(), [left, setLeft] = useState<string>(), is = over ?? first;
  // Closed here it is gone at once, and the address follows.
  if (left !== undefined && left !== over && left !== first) setLeft(undefined);
  const open = is === left || (only !== undefined && is !== only) ? undefined : is, was = useRef(open);
  useLayoutEffect(() => {
    if (was.current !== undefined && was.current !== open) drop?.();
    was.current = open;
  }, [open]);
  useBlocker({ shouldBlockFn: ({ action }) => !leaving && action !== "PUSH" && action !== "REPLACE", disabled: !held || open === undefined, enableBeforeUnload: false });
  const write = (to: string | undefined, replace: boolean) => void go({ to: ".", search: ((was: object) => ({ ...was, over: to })) as never, replace, viewTransition: false, ...(to && { state: { [STEP]: true } as never }) });
  const done = () => {
    if (open === undefined || leaving) return;
    setLeft(open);
    if (over === undefined) return;
    // One whose address was opened has no step before it that would be this page.
    if (!(history.state as Record<string, unknown> | null)?.[STEP]) return write(undefined, true);
    leaving = true;
    addEventListener("popstate", () => { leaving = false; }, { once: true });
    history.back();
  };
  return { open, held, done, close: () => { if (!held) done(); }, to: (id) => { if (leaving) return; setLeft(undefined); write(id, false); } };
}
