import { describe, expect, it } from "vitest";
import { read, SignedOut, Unavailable } from "./client";

const envelope = (outcome: "ok" | "nothing_found" | "unavailable") => ({
  outcome,
  when: "2026-12-22T10:00:00Z",
  from: { source: "graph", complete: true },
});

const answer = (status: number, data?: ReturnType<typeof envelope>) =>
  Promise.resolve({ data, response: new Response(null, { status }) });

describe("read", () => {
  it("returns ok and nothing found, which are answers", async () => {
    await expect(read(answer(200, envelope("ok")))).resolves.toMatchObject({ outcome: "ok" });
    await expect(read(answer(200, envelope("nothing_found")))).resolves.toMatchObject({ outcome: "nothing_found" });
  });

  it("never passes an unavailable read off as an answer", async () => {
    await expect(read(answer(200, envelope("unavailable")))).rejects.toBeInstanceOf(Unavailable);
  });

  it("treats a failed request or a body it cannot read as unavailable", async () => {
    await expect(read(Promise.reject(new TypeError("offline")))).rejects.toBeInstanceOf(Unavailable);
    await expect(read(answer(503))).rejects.toBeInstanceOf(Unavailable);
  });

  it("says signed out when no session is known", async () => {
    await expect(read(answer(401))).rejects.toBeInstanceOf(SignedOut);
  });
});
