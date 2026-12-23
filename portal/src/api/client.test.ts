import { describe, expect, it } from "vitest";
import { acted, api, every, Late, read, SignedOut, Unavailable, Unserved } from "./client";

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

  it("knows a route that is not there from an answer that did not come", async () => {
    const missing = (error: unknown) => read(Promise.resolve({ error, response: new Response(null, { status: 404 }) } as never));
    await expect(missing({ error: "not_found" })).rejects.toBeInstanceOf(Unserved);
    // Another 404 is of whatever stands before her.
    await expect(missing("<html>")).rejects.not.toBeInstanceOf(Unserved);
    await expect(read(Promise.reject(new DOMException("slow", "TimeoutError")))).rejects.toBeInstanceOf(Late);
    await expect(read(Promise.reject(new TypeError("offline")))).rejects.not.toBeInstanceOf(Late);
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

  it("says why it was refused, what was only done in part, and what Nora says of it", async () => {
    const told = (outcome: "complete" | "rejected" | "incomplete" | "unsupported" | "uncertain", payload: { reason: string | null; code?: string }) =>
      acted(Promise.resolve({ data: { outcome, payload }, response: new Response() }));
    await expect(told("rejected", { reason: "already_ended" })).resolves.toMatchObject({ outcome: "rejected", reason: "already_ended" });
    await expect(told("incomplete", { reason: null })).resolves.toEqual({ outcome: "incomplete", payload: { reason: null } });
    await expect(told("complete", { reason: null, code: "K7" })).resolves.toEqual({ outcome: "complete", payload: { reason: null, code: "K7" } });
    await expect(told("unsupported", { reason: null })).resolves.toMatchObject({ outcome: "rejected" });
    await expect(told("uncertain", { reason: "already_ended" })).resolves.toEqual({ outcome: "unavailable" });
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
