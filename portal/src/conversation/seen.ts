import { useThreadViewport, useThreadViewportStore } from "@assistant-ui/react";
import { focusManager } from "@tanstack/react-query";
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { PortalLine } from "../api/messages";
import { talk } from "./state";
import { ownStorage, unsent } from "./unsent";

const SEEN = "seen", NONE = "none";
const heard = (l: () => void) => focusManager.subscribe(l);

/** Notes which written line of hers was last looked at: the newest, while the conversation is open at its end on a page that is looked at. `lines` are those that were read, and undefined until they are. */
export function Seen({ lines }: { lines: PortalLine[] | undefined }) {
  const newest = lines && (lines.findLast((l) => l.from === "nora" && !l.spoken)?.id ?? NONE);
  const open = talk.open.use(), atEnd = useThreadViewport((s) => s.isAtBottom), viewport = useThreadViewportStore();
  const looking = useSyncExternalStore(heard, () => focusManager.isFocused()) && open && atEnd;
  /** The same in memory, for a device that refuses to keep it. */
  const held = useRef<string | null>(null);
  /** What another window looked at that this one has yet to read, and what was newest here then. */
  const ahead = useRef<{ id: string; newest: string | undefined }>(null);
  const read = useRef({ lines, newest });
  read.current = { lines, newest };
  useEffect(() => {
    const told = ({ key, newValue: id }: StorageEvent) => {
      if (id === null || key !== `nora/${unsent.get().who}/${SEEN}`) return;
      const here = read.current;
      if (id === here.newest) talk.wrote.set(false);
      else if (id !== NONE && !here.lines?.some((l) => l.id === id)) {
        ahead.current = { id, newest: here.newest };
        talk.wrote.set(false);
      }
    };
    addEventListener("storage", told);
    return () => { removeEventListener("storage", told); talk.wrote.set(false); };
  }, []);
  // Nothing here answers to what another window keeps, or two that look at once would write against each other without end.
  useEffect(() => {
    if (newest === undefined) return;
    const kept = ownStorage.getItem(SEEN) ?? held.current;
    const settled = held.current === newest || kept === newest || (kept !== null && ahead.current?.id === kept && ahead.current.newest === newest);
    // What she said before this device first showed the conversation is not called new.
    if ((looking || kept === null) && !settled) ownStorage.setItem(SEEN, (held.current = newest));
    talk.wrote.set(!looking && newest !== NONE && kept !== null && !settled);
  }, [newest, looking]);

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
  // Whoever writes from further back sees their message go. The library follows only an answer that streams, and none does here.
  const { length: waiting } = unsent.use().waiting, before = useRef(waiting);
  useEffect(() => {
    if (waiting > before.current) viewport.getState().scrollToBottom({ behavior: "instant" });
    before.current = waiting;
  }, [waiting, viewport]);
  return null;
}
