// What a change notice has the conversation read again, so that a step of hers does not wait for pages of old lines.
import type { InfiniteData, QueryClient } from "@tanstack/react-query";
import type { Read } from "./proposed";
import { portalLines, type PortalLine, type PortalLines } from "./messages";
import { q } from "./queries";

type Held = InfiniteData<Read<PortalLines>, string | null>;

const owed = ({ answer }: PortalLine) => answer === "waiting" || answer === "working";

/** The newest page put in place of what it covers. Null where all has to be read: it does not join on to what is held, or an older message is still owed its answer, which may be what changed. */
function joined({ pages: [first, ...older], pageParams }: Held, page: Read<PortalLines>): Held | null {
  const lines = page.payload?.lines ?? [], had = first?.payload?.lines ?? [];
  const at = had.findIndex((l) => l.id === lines[0]?.id);
  if (at < 0) return null;
  const kept = had.slice(0, at);
  if ([kept, ...older.map((p) => p.payload?.lines ?? [])].flat().some(owed)) return null;
  return { pages: [{ ...page, payload: { lines: [...kept, ...lines], before: first!.payload!.before } }, ...older], pageParams };
}

/** Reads the newest page again, and all of the others once no answer is owed any more: no notice tells of an older line that may no longer be seen. */
export async function readNewest(client: QueryClient): Promise<void> {
  const { queryKey } = q.portalLines, going = { queryKey, type: "active" } as const;
  const all = () => client.invalidateQueries({ queryKey }, { cancelRefetch: false });
  for (;;) {
    // A read that is going on may have been answered before the change, and would put its own answer over this one.
    if (client.isFetching(going)) await all();
    const held = client.getQueryData(queryKey);
    // After a read that failed, no line that is held can be relied on.
    if (!held || held.pages.length < 2 || client.getQueryState(queryKey)!.isInvalidated || !client.getQueryCache().findAll(going).length) return all();
    const page = await portalLines(null).catch(() => null);
    // What was let go of meanwhile does not come back with this answer.
    if (client.isFetching(going) || client.getQueryData(queryKey) !== held) continue;
    const next = page && joined(held, page);
    if (!next) return all();
    client.setQueryData(queryKey, next);
    return next.pages[0]!.payload!.lines.some(owed) ? undefined : all();
  }
}
