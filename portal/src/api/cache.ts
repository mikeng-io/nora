import { QueryCache, QueryClient, type QueryKey } from "@tanstack/react-query";
import { Late, Refused, SignedOut, Unavailable, Unserved } from "./client";
import { listening, live, noticed } from "./noticed";

/** How long an answer is taken for true, in ms: while notices come, one that they speak for is asked for again only when they say so, or after a good while. */
const FRESH = 15_000, TOLD = 5 * 60_000;
/** How long what no page shows is kept for whoever comes back to it, in ms. While no notice comes it goes sooner (./changes.ts). */
const KEPT = 30 * 60_000;
/** The stream has all it speaks for read again once somebody looks; the same again by the cache would ask twice. */
const byItself = (query: { queryKey: QueryKey }) => !(listening.get() && noticed(query));

/**
 * What Nora answered, for as long as the page shows it. Each person has one of their own, so what one
 * of them read can never be drawn for another; `ended` is told when she says that nobody is signed in.
 */
export const newCache = (ended?: () => void) => new QueryClient({
  queryCache: endings(ended),
  defaultOptions: {
    queries: {
      staleTime: (query) => (live.get() && noticed(query) ? TOLD : FRESH),
      gcTime: KEPT,
      refetchOnWindowFocus: byItself,
      // One that is made whether or not there is a way to Nora does not wait for it to come back.
      refetchOnReconnect: (query) => query.options.networkMode !== "always" && byItself(query),
      // Nora saying that she cannot is an answer; only silence is asked again.
      retry: (count, error) => ![SignedOut, Refused, Unserved, Late].some((last) => error instanceof last) && !(error instanceof Unavailable && error.when) && count < 2,
    },
  },
});

/** A read that is refused again and again, though Nora says who is signed in, is told once: it is that read's own fault. */
function endings(ended?: () => void) {
  const told = new Set<string>();
  return new QueryCache({
    onSuccess: (_, { queryHash }) => void told.delete(queryHash),
    onError: (error, { queryHash }) => {
      if (!(error instanceof SignedOut) || told.has(queryHash)) return;
      told.add(queryHash);
      ended?.();
    },
  });
}
