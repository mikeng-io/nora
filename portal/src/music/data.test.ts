import { afterEach, expect, test, vi } from "vitest";

afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.resetModules(); });

test("a song's sound and its picture are asked of Nora, never of the music service", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const { pictureOf, soundOf } = await import("./data");
  expect([soundOf("s1"), pictureOf("picture-s1")]).toEqual(["/v1/music/blobs/s1", "/v1/music/blobs/picture-s1"]);
});

test("a refusal of Nora's keeps its reason and how the list stands, and an empty search answer is not kept", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("fetch", async () => Response.json({ outcome: "rejected", when: "now", payload: { reason: "list_full", list: { revision: 1 } } }));
  vi.resetModules();
  const { session } = await import("../shell/session");
  session.set({ ...session.get(), person: "you" });
  const { change, music } = await import("./data");
  expect(await change("u", { id: "i", kind: "add", subject: "s" })).toEqual({ outcome: "rejected", reason: "list_full", when: "now", list: { revision: 1 } });
  const kept = (payload: unknown) => (music.found("u", "words").staleTime as (query: unknown) => number)({ state: { data: { payload } } });
  expect([kept({ items: [], complete: false }), kept({ items: ["a"], complete: false }), kept({ items: ["a"], complete: true })]).toEqual([0, 0, 300_000]);
});
