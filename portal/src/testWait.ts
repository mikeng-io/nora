import { focusManager, type QueryClient, type QueryKey } from "@tanstack/react-query";
import { act } from "react";
import { onTestFinished } from "vitest";

/** Checks once React is done. A check that fails inside `act` throws away what React had queued, so what was to come never would. */
export const onceDone = async (check: () => unknown) => {
  await act(async () => {});
  await check();
};

/**
 * Before a test puts an answer of its own into a page. What the page reads again by itself, over the sample every few seconds, it
 * reads only while it is looked at: from here on nobody looks, and a read under way is given up.
 */
export async function unread(client: QueryClient, queryKey: QueryKey) {
  focusManager.setFocused(false);
  onTestFinished(() => focusManager.setFocused(undefined));
  await client.cancelQueries({ queryKey });
}

type Positions = { from: { failed?: string[] }; payload: { complete: boolean; items: { person: { id: string; name: string | null }; sharing: string; position: { coordinate: object; taken_at: string; driving: boolean } | null; place: object | null; since: string | null }[] } };
/** What was read of where people are, changed as if Nora had answered so. The page would read it anew every 1.5 s. */
export const positionsIn = (client: QueryClient, to: (read: Positions["payload"], all: Positions) => void) => act(async () => {
  await unread(client, ["positions"]);
  client.setQueryData(["positions"], (was: Positions | undefined) => { const now = structuredClone(was!); to(now.payload, now); return now; });
});

/**
 * Called before a page begins to wait. A wait of its own of the lengths meant ends when this is called, and never by the clock. It
 * fails when nothing waits: the page gave it up. A test fails too in which none ever began: the page's own length is another now.
 */
export function waitEnds(meant: (ms: number) => boolean) {
  const soon = globalThis.setTimeout, never = globalThis.clearTimeout, waiting = new Map<number, () => void>();
  let last = 0;
  const begins = ((does: () => void, ms = 0) => { if (!meant(ms)) return soon(does, ms); waiting.set((last -= 1), does); return last; }) as unknown as typeof soon;
  const gives = ((which?: number) => { if (!waiting.delete(which!)) never(which); }) as typeof never;
  globalThis.setTimeout = begins;
  globalThis.clearTimeout = gives;
  // Where the tests' own end has put the timers back by then, the ones from before this are no longer the right ones.
  onTestFinished(() => {
    if (globalThis.setTimeout === begins) globalThis.setTimeout = soon;
    if (globalThis.clearTimeout === gives) globalThis.clearTimeout = never;
    if (!last) throw new Error("the page never began a wait of that length");
  });
  return () => act(async () => {
    const all = [...waiting.values()];
    if (!all.length) throw new Error("the page waits for nothing of that length");
    waiting.clear();
    for (const end of all) end();
  });
}
