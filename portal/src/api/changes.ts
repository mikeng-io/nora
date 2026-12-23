// Nora's change notices. A notice says that something changed and never what, so the page reads again.
import type { QueryClient } from "@tanstack/react-query";
import { attempt, store } from "../shell/store";

const ROOMS = ["rooms"], CLAIMS = ["claims"];
/** What no notice names as lost, though it goes with whatever else somebody may no longer see. */
const BESIDE = [ROOMS, CLAIMS];
/** Which reads a notice makes stale, by the contract and collection it names. */
const READS: Record<string, string[][]> = {
  "graph/messages": [["portal-lines"]],
  "graph/holdings": [["graph"], CLAIMS],
  "graph/threads": [["threads"], ["thread"]],
  "files/documents": [["documents"]],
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

/** Reads again what may have been lost with something else. Most of it is still theirs and keeps its place meanwhile, but it does not outlast a read that fails. */
async function doubted(client: QueryClient, queryKey: string[]) {
  client.removeQueries({ queryKey, type: "inactive" });
  await client.invalidateQueries({ queryKey });
  await client.resetQueries({ queryKey, predicate: ({ state }) => state.status === "error" && state.data !== undefined });
}

function told(client: QueryClient, again: (queryKey: string[]) => Promise<void>, data: string) {
  const notice = attempt(() => JSON.parse(data) as { contract?: string; collection?: string; kind?: string }, {});
  const named = READS[`${notice.contract}/${notice.collection}`] ?? [];
  // What may no longer be seen goes at once; what only changed stays until the new answer is there.
  if (notice.kind !== "access_changed") for (const queryKey of named) void again(queryKey);
  else {
    for (const queryKey of named) if (!BESIDE.includes(queryKey)) void client.resetQueries({ queryKey });
    for (const queryKey of BESIDE) void doubted(client, queryKey);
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
      for (const queryKey of [...Object.values(READS).flat(), ROOMS]) void client.invalidateQueries({ queryKey });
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
