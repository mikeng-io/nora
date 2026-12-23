// Nora's change notices. A notice says that something changed and never what, so the page reads again.
import type { QueryClient } from "@tanstack/react-query";
import { attempt, store } from "../shell/store";

/** Which reads a notice makes stale, by the contract and collection it names. */
const READS: Record<string, string[][]> = {
  "graph/messages": [["portal-lines"]],
  "graph/holdings": [["graph"]],
  "graph/threads": [["threads"], ["thread"]],
  "files/documents": [["documents"]],
  "presence/positions": [["positions"]],
  "presence/places": [["map", "places"]],
  "presence/stays": [["map", "stays"]],
  "presence/trips": [["map", "trips"]],
  "presence/times-together": [["map", "together"]],
  "management/identities": [["people"], ["looks"], ["recognition"], ["rooms"], ["room-people"], ["room-threads"]],
  "system/health": [["health"]],
  "music/lists": [["music"]],
  "music/songs": [["music-songs"], ["music-loudness"]],
};

/** An install may serve no notices at all, so a page that is refused soon asks for them only now and then. */
const LONGEST_WAIT = 10 * 60_000;

/** Whether notices are coming. While they are not, what must not be missed is asked for at intervals. */
export const live = store(false);

/** Reads again, and once more if something changed meanwhile: were each notice to begin the read anew, it might never end. */
function rereading(client: QueryClient) {
  const going = new Map<string, boolean>();
  return async (queryKey: string[]) => {
    const key = queryKey.join(), busy = going.has(key);
    going.set(key, busy);
    if (busy) return;
    do {
      // A read that is going on already may have been answered before the change. One that nobody watches is not waited for, so counting it would go round without end.
      going.set(key, client.isFetching({ queryKey, type: "active" }) > 0);
      await client.invalidateQueries({ queryKey }, { cancelRefetch: false });
    } while (going.get(key));
    going.delete(key);
  };
}

function told(client: QueryClient, again: (queryKey: string[]) => Promise<void>, data: string) {
  const notice = attempt(() => JSON.parse(data) as { contract?: string; collection?: string; kind?: string }, {});
  for (const queryKey of READS[`${notice.contract}/${notice.collection}`] ?? []) {
    // What may no longer be seen goes at once; what only changed stays until the new answer is there.
    void (notice.kind === "access_changed" ? client.resetQueries({ queryKey }) : again(queryKey));
  }
}

/** Listens while the page is looked at. A page that listens again reads again, since it may have missed something. */
export function listen(client: QueryClient): () => void {
  let source: EventSource | null = null;
  let again: ReturnType<typeof setTimeout> | undefined;
  let wait = 1_000;
  const reread = rereading(client);
  const open = () => {
    if (source || document.hidden) return;
    const mine = (source = new EventSource("/v1/changes"));
    mine.onopen = () => {
      wait = 1_000;
      live.set(true);
      for (const queryKey of Object.values(READS).flat()) void client.invalidateQueries({ queryKey });
    };
    mine.onmessage = (e: MessageEvent<string>) => told(client, reread, e.data);
    mine.onerror = () => {
      live.set(false);
      // The browser tries again by itself unless it was refused.
      if (mine.readyState !== EventSource.CLOSED) return;
      source = null;
      again = setTimeout(open, wait);
      wait = Math.min(wait * 2, LONGEST_WAIT);
    };
  };
  const close = () => {
    clearTimeout(again);
    source?.close();
    source = null;
    live.set(false);
  };
  const look = () => (document.hidden ? close() : open());
  open();
  document.addEventListener("visibilitychange", look);
  return () => (document.removeEventListener("visibilitychange", look), close());
}
