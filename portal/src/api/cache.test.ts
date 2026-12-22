import { expect, test, vi } from "vitest";
import { newCache } from "./cache";
import { SignedOut } from "./client";

test("a refused read asks once whether the session has ended, and again only after it has worked", async () => {
  const ended = vi.fn();
  const cache = newCache(ended);
  let refused = true;
  const read = (key: string) => cache.fetchQuery({ queryKey: [key], staleTime: 0, networkMode: "always", queryFn: async () => { if (refused) throw new SignedOut(); return 1; } }).catch(() => {});
  await read("a");
  await read("a");
  expect(ended).toHaveBeenCalledTimes(1);
  await read("b");
  expect(ended).toHaveBeenCalledTimes(2);
  refused = false;
  await read("a");
  refused = true;
  await read("a");
  expect(ended).toHaveBeenCalledTimes(3);
});
