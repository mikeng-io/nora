import { QueryCache, QueryClient } from "@tanstack/react-query";
import { SignedOut, Unavailable } from "./client";

/**
 * What Nora answered, for as long as the page shows it. Each person has one of their own, so what one
 * of them read can never be drawn for another; `ended` is told when she says that nobody is signed in.
 */
export const newCache = (ended?: () => void) => new QueryClient({
  queryCache: new QueryCache({ onError: (error) => { if (error instanceof SignedOut) ended?.(); } }),
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      // Nora saying that she cannot is an answer; only silence is asked again.
      retry: (count, error) => !(error instanceof SignedOut) && !(error instanceof Unavailable && error.when) && count < 2,
    },
  },
});
