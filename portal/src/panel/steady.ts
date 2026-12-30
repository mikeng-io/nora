import type { UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";

type Read = { data?: unknown; error: unknown; isFetched: boolean; dataUpdatedAt?: number };
/** A read that keeps saying why it failed while it is tried again. By itself it would have neither an answer nor a fault then, and the page would wait for it anew each time. */
export function useSteadyRead<T extends Read>(read: T): Pick<T, "data" | "error" | "isFetched"> & { dataUpdatedAt: T extends { dataUpdatedAt: infer A } ? A : undefined } {
  const { data, error, isFetched, dataUpdatedAt } = read, [last, setLast] = useState<T["error"] | null>(null);
  if (error && error !== last) setLast(error);
  return { data, error: (error ?? (!data && isFetched ? last : null)) as T["error"], isFetched, dataUpdatedAt: dataUpdatedAt as T extends { dataUpdatedAt: infer A } ? A : undefined };
}
/** What is read by a right, for as long as they have it. What was read before is nobody's once it is gone, though the page that shows it stays. */
export const ifTheirs = <T>(may: boolean, read: UseQueryResult<T>): UseQueryResult<T> => (may ? read : ({ ...read, data: undefined, error: null } as UseQueryResult<T>));
