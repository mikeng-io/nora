import { expect, test, vi } from "vitest";
import { newCache } from "./cache";
import { Late, SignedOut, Unavailable, Unserved } from "./client";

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

test("only silence is asked again by itself: not what no route serves, and not what already took the longest wait", async () => {
  vi.useFakeTimers();
  const asked = async (error: Error) => {
    const read = vi.fn(async () => { throw error; });
    const end = newCache().fetchQuery({ queryKey: ["a"], networkMode: "always", queryFn: read, retry: newCache().getDefaultOptions().queries!.retry! }).catch(() => {});
    await vi.advanceTimersByTimeAsync(10_000);
    await end;
    return read.mock.calls.length;
  };
  expect([await asked(new Unserved()), await asked(new Late()), await asked(new Unavailable("w")), await asked(new Unavailable())]).toEqual([1, 1, 1, 3]);
  vi.useRealTimers();
});
