import { useThreadViewport, useThreadViewportStore } from "@assistant-ui/react";
import { focusManager } from "@tanstack/react-query";
import { useEffect, useReducer, useRef, useSyncExternalStore } from "react";
import { talk } from "./state";
import { ownStorage } from "./unsent";

const SEEN = "seen", NONE = "none";
const heard = (l: () => void) => focusManager.subscribe(l);

/** Notes which line of hers was last looked at: the newest, while the conversation is open at its end on a page that is looked at. `newest` is null where she has said nothing, and undefined until that is known. */
export function Seen({ newest }: { newest: string | null | undefined }) {
  const open = talk.open.use(), atEnd = useThreadViewport((s) => s.isAtBottom), viewport = useThreadViewportStore();
  const looking = useSyncExternalStore(heard, () => focusManager.isFocused()) && open && atEnd;
  const [elsewhere, told] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    addEventListener("storage", told);
    return () => { removeEventListener("storage", told); talk.wrote.set(false); };
  }, []);
  useEffect(() => {
    if (newest === undefined) return;
    const kept = ownStorage.getItem(SEEN), last = newest ?? NONE;
    // What she said before this device first showed the conversation is not called new.
    if ((looking || kept === null) && kept !== last) ownStorage.setItem(SEEN, last);
    talk.wrote.set(!looking && newest !== null && kept !== null && kept !== last);
  }, [newest, looking, elsewhere]);

  // The library takes the lines for a scroll back where they are put in place of a shape that did not fit, and then stays where it is.
  const known = newest !== undefined;
  useEffect(() => { if (known) viewport.getState().scrollToBottom({ behavior: "instant" }); }, [known, viewport]);
  // It opens at its end, unless its person had gone back in it.
  const ended = useRef(true);
  useEffect(() => {
    if (!open) return;
    if (ended.current) viewport.getState().scrollToBottom({ behavior: "instant" });
    return () => { ended.current = viewport.getState().isAtBottom; };
  }, [open, viewport]);
  return null;
}
