import { QueryCache, QueryClient } from "@tanstack/react-query";
import { Late, Refused, SignedOut, Unavailable, Unserved } from "./client";

/**
 * What Nora answered, for as long as the page shows it. Each person has one of their own, so what one
 * of them read can never be drawn for another; `ended` is told when she says that nobody is signed in.
 */
export const newCache = (ended?: () => void) => new QueryClient({
  queryCache: endings(ended),
  defaultOptions: {
    queries: {
      staleTime: 15_000,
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
