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
