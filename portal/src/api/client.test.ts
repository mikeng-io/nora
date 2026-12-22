import { describe, expect, it } from "vitest";
import { acted, api, every, read, SignedOut, Unavailable } from "./client";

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

  it("knows Nora saying she cannot tell from not reaching her, so only the second is tried again", async () => {
    const told = { data: undefined, error: envelope("unavailable"), response: new Response(null, { status: 503 }) };
    await expect(read(Promise.resolve(told))).rejects.toMatchObject({ when: "2026-12-22T10:00:00Z" });
    await expect(read(answer(503))).rejects.toMatchObject({ when: undefined });
  });

  it("says signed out when no session is known", async () => {
    await expect(read(answer(401))).rejects.toBeInstanceOf(SignedOut);
  });
});

describe("acted", () => {
  const ended = (status: number, answer: { outcome?: "complete" | "denied" | "uncertain" | "pending"; error?: string }) =>
    acted(Promise.resolve({ data: answer.outcome && { outcome: answer.outcome }, error: answer.error && { error: answer.error }, response: new Response(null, { status }) }));

  it("tells done from refused, and says neither when Nora did not say so herself", async () => {
    await expect(ended(200, { outcome: "complete" })).resolves.toEqual({ outcome: "complete" });
    await expect(ended(200, { outcome: "denied" })).resolves.toEqual({ outcome: "denied" });
    for (const outcome of ["uncertain", "pending"] as const) await expect(ended(200, { outcome })).resolves.toEqual({ outcome: "unavailable" });
    await expect(ended(403, { error: "forbidden" })).resolves.toEqual({ outcome: "unavailable" });
    for (const status of [400, 413]) await expect(ended(status, { error: "bad_request" })).resolves.toEqual({ outcome: "rejected" });
  });

  it("stops when the person it was for is not the one signed in", async () => {
    const end = (person: string) => acted(api.POST("/v1/management/operations", {
      params: { header: { "Nora-Person": person } }, body: { id: "op", kind: "end_session", subject: "session-other" },
    }));
    await expect(end("person-theo")).rejects.toBeInstanceOf(SignedOut);
    await expect(ended(401, { error: "not signed in" })).rejects.toBeInstanceOf(SignedOut);
  });
});

describe("every", () => {
  const list = (...complete: boolean[]) => every(async (cursor) => {
    const at = Number(cursor ?? 0);
    return { payload: { items: [at], complete: complete[at]!, next_cursor: at + 1 < complete.length ? String(at + 1) : null } };
  });

  it("holds the rows of every page, and is complete only if each of them was", async () => {
    await expect(list(true, true, true)).resolves.toMatchObject({ payload: { items: [0, 1, 2], complete: true } });
    await expect(list(true, false, true)).resolves.toMatchObject({ payload: { items: [0, 1, 2], complete: false } });
  });
});
