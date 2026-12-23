import { useEffect, useRef } from "react";
import type { MessageKey } from "../i18n";
import { useAct } from "../shell/act";

/** Gives the keyboard a place where what it was on is gone. The window that asked for proof takes it along, so that one closes first. */
export function settle(next: HTMLElement | null | undefined) {
  const give = () => { if (document.activeElement === document.body) next?.focus({ preventScroll: true }); };
  const window = document.querySelector("dialog[open]");
  if (window) window.addEventListener("close", () => setTimeout(give), { once: true });
  else give();
}

/** `useAct`, after which the keyboard is back on what was pressed: a button cannot hold it while it waits, nor can one behind the window that asks for proof. */
export function useActHere(why?: Partial<Record<string, MessageKey>>): ReturnType<typeof useAct> {
  const { act, busy, failure } = useAct(why), pressed = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (busy) return;
    settle(pressed.current);
    pressed.current = null;
  }, [busy]);
  return { busy, failure, act: (work) => { pressed.current = document.activeElement as HTMLElement | null; return act(work); } };
}
