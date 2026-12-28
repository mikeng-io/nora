import { focusManager, type QueryClient } from "@tanstack/react-query";
import { act } from "react";
import { onTestFinished } from "vitest";

/** Checks once React is done. A check that fails inside `act` throws away what React had queued, so what was to come never would. */
export const onceDone = async (check: () => unknown) => {
  await act(async () => {});
  await check();
};

type Positions = { from: { failed?: string[] }; payload: { complete: boolean; items: { person: { id: string; name: string | null }; sharing: string; position: { coordinate: object; taken_at: string; driving: boolean } | null; place: object | null; since: string | null }[] } };
/**
 * What was read of where people are, changed as if Nora had answered so. Over the sample a page reads it anew every 1.5 s while
 * it is looked at, and would soon have the old answer again: so from then on nobody looks.
 */
export const positionsIn = (client: QueryClient, to: (read: Positions["payload"], all: Positions) => void) => act(async () => {
  focusManager.setFocused(false);
  onTestFinished(() => focusManager.setFocused(undefined));
  await client.cancelQueries({ queryKey: ["positions"] });
  client.setQueryData(["positions"], (was: Positions | undefined) => { const now = structuredClone(was!); to(now.payload, now); return now; });
});
