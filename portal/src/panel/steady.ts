import type { UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";

type Read = { data?: unknown; error: unknown; isFetched: boolean };
/** A read that keeps saying why it failed while it is tried again. By itself it would have neither an answer nor a fault then, and the page would wait for it anew each time. */
export function useSteady<T extends Read>(read: T): Pick<T, "data" | "error" | "isFetched"> & { dataUpdatedAt: T extends { dataUpdatedAt: infer A } ? A : never } {
  const { data, error, isFetched } = read, [last, setLast] = useState<unknown>(null);
  if (error && error !== last) setLast(error);
  return { data, error: error ?? (!data && isFetched ? last : null), isFetched, dataUpdatedAt: (read as unknown as { dataUpdatedAt: never }).dataUpdatedAt } as never;
}
/** What is read by a right, for as long as they have it. What was read before is nobody's once it is gone, though the page that shows it stays. */
export const ifTheirs = <T>(may: boolean, read: UseQueryResult<T>): UseQueryResult<T> => (may ? read : ({ ...read, data: undefined, error: null } as UseQueryResult<T>));
