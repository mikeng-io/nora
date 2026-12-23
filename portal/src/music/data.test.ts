import { afterEach, expect, test, vi } from "vitest";

afterEach(() => { vi.unstubAllEnvs(); vi.resetModules(); });

test("a song's sound and its picture are asked of Nora, never of the music service", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const { pictureOf, soundOf } = await import("./data");
  expect([soundOf("s1"), pictureOf("picture-s1")]).toEqual(["/v1/music/blobs/s1", "/v1/music/blobs/picture-s1"]);
});
