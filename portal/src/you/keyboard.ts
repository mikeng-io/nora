import { useEffect, useRef } from "react";
import type { MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { giveBack } from "../shell/proof";

/** Gives the keyboard a place where what it was on is gone. The window that asked for proof takes it along, so that one closes first. */
export function settle(next: HTMLElement | null | undefined) {
  if (document.querySelector(".proof")) giveBack(next);
  else if (document.activeElement === document.body) next?.focus({ preventScroll: true });
}

/** `useAct`, after which the keyboard is back on what was pressed: a button cannot hold it while it waits, nor can one behind the window that asks for proof. */
export function useActHere(why?: Partial<Record<string, MessageKey>>): ReturnType<typeof useAct> {
  const { act, busy, failure, forget } = useAct(why), pressed = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (busy) return;
    settle(pressed.current);
    pressed.current = null;
  }, [busy]);
  return { busy, failure, forget, act: (work) => { pressed.current = document.activeElement as HTMLElement | null; return act(work); } };
}
