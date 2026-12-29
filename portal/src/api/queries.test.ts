import { afterEach, expect, test, vi } from "vitest";

const person = (id: string, self = false) => ({ id, name: id.toUpperCase() as string | null, self, look: null });
/** The portal with Nora herself asked, answering with these people. */
async function asked(items: ReturnType<typeof person>[] | null) {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  const body = { outcome: items ? "ok" : "unavailable", when: "2026-12-22T10:00:00Z", from: { source: "people.identities", complete: true }, payload: items && { items, order: "self,name,id", complete: true } };
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } }));
  const [{ q }, client, { panel }] = [await import("./queries"), await import("./client"), await import("./panel")];
  return { me: () => (q.me(0).queryFn as () => Promise<unknown>)(), Unavailable: client.Unavailable, Unserved: client.Unserved, panel };
}
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

test("the identity that Nora marks as the asker's is who is signed in", async () => {
  await expect((await asked([person("b"), person("a", true)])).me()).resolves.toMatchObject({ payload: { person: { id: "a", name: "A" } } });
});

test("one whose own name Nora cannot tell is shown as you, never by an id", async () => {
  await expect((await asked([{ ...person("a", true), name: null }])).me()).resolves.toMatchObject({ payload: { person: { id: "a", name: "You" } } });
});

test("nobody, only other people or no answer is never taken for somebody", async () => {
  for (const items of [[], [person("a")], [person("a"), person("b")], null]) {
    const { me, Unavailable } = await asked(items);
    await expect(me()).rejects.toBeInstanceOf(Unavailable);
  }
});

test("with Nora herself asked, what she does not serve yet is unavailable and never the sample", async () => {
  const { panel, Unserved } = await asked([person("a")]);
  const read = panel.acts({});
  await expect((read.queryFn as (ctx: { pageParam: null }) => Promise<unknown>)({ pageParam: null })).rejects.toBeInstanceOf(Unserved);
});

test("with Nora herself asked, other instances come from /v1/management/instances", async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  const seen: string[] = [];
  vi.stubGlobal("fetch", async (r: Request) => {
    seen.push(new URL(r.url).pathname);
    return new Response(JSON.stringify({
      outcome: "ok", when: "2026-12-22T10:00:00Z", from: { source: "management.instances", complete: true },
      payload: { items: [{ id: "fern", name: "Fern", url: "https://fern.example/" }], order: "id", complete: true, next_cursor: null },
    }), { headers: { "Content-Type": "application/json" } });
  });
  const { q } = await import("./queries");
  await expect((q.others.queryFn as () => Promise<unknown>)()).resolves.toMatchObject({
    outcome: "ok",
    payload: { items: [{ id: "fern", name: "Fern", url: "https://fern.example/" }] },
  });
  expect(seen).toEqual(["/v1/management/instances"]);
});

test("a question that Nora refuses is not asked again, and one that nobody answered is", async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  const fetched = vi.fn<() => Promise<Response>>();
  vi.stubGlobal("fetch", fetched);
  vi.useFakeTimers({ shouldAdvanceTime: true, advanceTimeDelta: 500 });
  try {
    const [{ holders }, { newCache }] = [await import("./managed"), await import("./cache")], { onlineManager } = await import("@tanstack/react-query");
    onlineManager.setOnline(true);
    const times = async (answer: () => Promise<Response>) => {
      fetched.mockReset().mockImplementation(answer);
      await newCache().fetchQuery({ queryKey: ["one"], queryFn: () => holders("unit", "", "gone"), retry: newCache().getDefaultOptions().queries!.retry! }).catch(() => {});
      return fetched.mock.calls.length;
    };
    expect(await times(async () => new Response(JSON.stringify({ error: "invalid_cursor" }), { status: 400 }))).toBe(1);
    expect(await times(() => Promise.reject(new TypeError("no way there")))).toBe(3);
  } finally { vi.useRealTimers(); }
});

test("a day is read page by page, and one that was read whole after it was over is not asked for again", async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  const asked: URL[] = [], END = Date.parse("2026-12-20T16:00:00Z"), HOUR = 3_600_000;
  let when = END + 2 * HOUR, complete = true;
  vi.stubGlobal("fetch", async (r: Request) => {
    const url = new URL(r.url), first = !url.searchParams.has("cursor");
    asked.push(url);
    return new Response(JSON.stringify({ outcome: "ok", when: new Date(when).toISOString(), payload: { items: [first ? "a" : "b"], complete, next_cursor: first ? "more" : null } }), { headers: { "Content-Type": "application/json" } });
  });
  const [{ q }, { newCache }, { zone }] = [await import("./queries"), await import("./cache"), await import("../zone")];
  zone.set("Asia/Hong_Kong");
  const again = async () => {
    const cache = newCache();
    vi.setSystemTime(when);
    const read = await cache.fetchQuery(q.trips("2026-12-20") as never) as { payload: { items: string[] } };
    vi.setSystemTime(when + HOUR);
    asked.length = 0;
    await cache.fetchQuery(q.trips("2026-12-20") as never);
    return [read.payload.items, asked.length];
  };
  vi.useFakeTimers({ toFake: ["Date"] });
  try {
    expect(await again()).toEqual([["a", "b"], 0]);
    expect(asked).toEqual([]);
    complete = false;
    expect(await again()).toEqual([["a", "b"], 2]);
    expect(asked.map((u) => u.pathname + u.search)).toEqual(["/v1/presence/trips?date=2026-12-20&limit=200", "/v1/presence/trips?date=2026-12-20&limit=200&cursor=more"]);
    // The day was over by then, and its record not.
    [complete, when] = [true, END + HOUR / 2];
    expect(await again()).toEqual([["a", "b"], 2]);
  } finally { vi.useRealTimers(); }
});
