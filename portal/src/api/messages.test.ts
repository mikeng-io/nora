import { InfiniteQueryObserver, QueryClient } from "@tanstack/react-query";
import { afterEach, expect, test, vi } from "vitest";

/** The room as Nora herself answers it. `asked` keeps what was sent to her. */
async function room(answers: [number, unknown][]) {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  const asked: { url: URL; body: unknown; person: string | null }[] = [];
  vi.stubGlobal("fetch", async (r: Request) => {
    asked.push({ url: new URL(r.url), body: r.method === "POST" ? await r.json() : null, person: r.headers.get("Nora-Person") });
    const [status, body] = answers.shift()!;
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  });
  return { asked, ...(await import("./messages")), SignedOut: (await import("./client")).SignedOut };
}
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const from = { source: "conversation.messages", complete: true, failed: [] };
const item = (id: string, author: string, text: string | null, attachments: unknown[] = []) => ({ id, author, text, sent_at: "2026-12-22T10:00:00Z", platform: "portal", attachments });
const said = { id: "op", text: "hello", about: { kind: "thread" as const, id: "t", label: "Dinner" }, answers: null };

test("the room is read newest first and shown in the order it was said", async () => {
  const { portalLines, asked } = await room([[200, { outcome: "ok", when: "w", from, payload: { items: [item("b", "nora", null, [{ key: "k", media_type: "image/png" }]), item("a", "person", "hi")], order: "", complete: true, next_cursor: "older" } }]]);
  const { payload } = await portalLines("here");
  expect(payload!.lines.map((l) => [l.id, l.from, l.text, l.files])).toEqual([["a", "person", "hi", []], ["b", "nora", "", [{ key: "k", media_type: "image/png" }]]]);
  expect(payload!.before).toBe("older");
  expect(Object.fromEntries(asked[0]!.url.searchParams)).toEqual({ room: "portal", cursor: "here" });
});

test("the room is read again as far back as it was read, so a line that may no longer be seen goes from there too", async () => {
  const page = (ids: string[], next_cursor: string | null) => [200, { outcome: "ok", when: "w", from, payload: { items: ids.map((id) => item(id, "nora", id)), order: "", complete: true, next_cursor } }] as [number, unknown];
  await room([page(["d", "c"], "c"), page(["b", "a"], null), page(["e", "d"], "d"), page(["c", "a"], null)]);
  const { q } = await import("./queries");
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const watched = new InfiniteQueryObserver(client, q.portalLines);
  const stop = watched.subscribe(() => {});
  const ids = () => [...watched.getCurrentResult().data!.pages].reverse().flatMap((p) => p.payload!.lines.map((l) => l.id)).join("");
  await vi.waitFor(() => expect(ids()).toBe("cd"));
  await watched.fetchNextPage();
  expect([ids(), watched.getCurrentResult().hasNextPage]).toEqual(["abcd", false]);
  await client.invalidateQueries({ queryKey: ["portal-lines"] });
  expect(ids()).toBe("acde");
  stop();
});

test("a message goes in its writer's name with nothing Nora would refuse, and comes back with the room's name for it", async () => {
  const { send, asked } = await room([[200, { outcome: "complete", when: "w", from, payload: { id: "op", kind: "message", subject: "line-7", outcome: "complete", recorded_at: "w" } }]]);
  await expect(send("a", said)).resolves.toEqual({ outcome: "complete", line: "line-7" });
  // What it is called is Nora's to say, so only which one it is goes to her.
  expect(asked[0]).toEqual(expect.objectContaining({ person: "a", body: { id: "op", kind: "message", text: "hello", reply_to: null, about: { kind: "thread", id: "t" } } }));
});

test("a message about nothing says nothing of it, so that sent again it is the same as before", async () => {
  const { send, asked } = await room([[200, { outcome: "complete", when: "w", from, payload: null }]]);
  await send("a", { ...said, about: null });
  expect(asked[0]!.body).not.toHaveProperty("about");
});

test("only what Nora can read for the conversation can be asked about", async () => {
  const { askable, refers } = await room([]);
  expect((["thread", "row", "document", "person", "place"] as const).filter(refers)).toEqual(["thread", "row", "document"]);
  expect([askable.thread({ text: "Dinner" }), askable.thread({ text: null })]).toEqual([true, false]);
  expect([askable.document({ platform: "portal" }), askable.document({ platform: "signal" })]).toEqual([true, false]);
  const row = (kind: string, form: string, text: string | null, attached: { kind: string }[] = []) => askable.row({ kind, form, text, attached } as Parameters<typeof askable.row>[0]);
  expect([row("claim", "fact", "Tea"), row("claim", "fact", null), row("item", "message", "hi"), row("item", "message", null), row("item", "media", null), row("aggregate", "exchange", null), row("item", "message", null, [{ kind: "voice" }])]).toEqual([true, false, true, false, false, true, true]);
});

test("what a message was asked about is shown by the name it has now, and by none when that is not told", async () => {
  const about = (name: string | null) => ({ about: { kind: "thread", id: "t", name } });
  const { portalLines } = await room([[200, { outcome: "ok", when: "w", from, payload: { items: [{ ...item("b", "person", "why?"), ...about(null) }, { ...item("a", "person", "why?"), ...about("Dinner on Wednesday") }], order: "", complete: true, next_cursor: null } }]]);
  expect((await portalLines(null)).payload!.lines.map((l) => l.about)).toEqual([{ kind: "thread", id: "t", label: "Dinner on Wednesday" }, { kind: "thread", id: "t", label: "" }]);
});

test("the sample is sent only the kind and the id, and names the thing itself", async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "sample");
  const { portalLines, send } = await import("./messages");
  const about = { kind: "person" as const, id: "person-theo", label: "not sent" };
  const { line } = await send("person-you", { ...said, about });
  const asked = (await portalLines(null)).payload!.lines.find((l) => l.id === line);
  expect(asked!.about).toEqual({ ...about, label: "Theo" });
});

test("a message names the line of hers it answers and the words picked, and so does what is read back", async () => {
  const reply_to = { message_id: "7", part: "at nine" };
  const { portalLines, send, asked } = await room([
    [200, { outcome: "complete", when: "w", from, payload: { id: "op", kind: "message", subject: "8", outcome: "complete", recorded_at: "w" } }],
    [200, { outcome: "ok", when: "w", from, payload: { items: [{ ...item("8", "person", "why?"), reply_to }, item("7", "nora", "Monday at nine.")], order: "", complete: true, next_cursor: null } }],
  ]);
  await send("a", { ...said, answers: { line: "7", part: "at nine" } });
  expect(asked[0]!.body).toMatchObject({ reply_to });
  const { payload } = await portalLines(null);
  expect(payload!.lines.map((l) => l.answers)).toEqual([null, { line: "7", part: "at nine" }]);
});

test("the picked words come out of her line again, however far back it is, and without it only the line is named", async () => {
  const page = (id: string, text: string, next_cursor: string | null) => [200, { outcome: "ok", when: "w", from, payload: { items: [item(id, "nora", text)], order: "", complete: true, next_cursor } }] as [number, unknown];
  const { pickedAgain, portalLines, asked } = await room([page("9", "Later.", "older"), page("9", "Later.", "older"), page("7", "Monday at nine.", null), page("9", "Later.", null)]);
  const atHand = (await portalLines(null)).payload!.lines;
  await expect(pickedAgain({ line: "9", part: [0, 5] }, atHand)).resolves.toEqual({ line: "9", part: "Later" });
  expect(asked).toHaveLength(1);
  await expect(pickedAgain({ line: "7", part: [7, 14] }, atHand)).resolves.toEqual({ line: "7", part: "at nine" });
  await expect(pickedAgain({ line: "7", part: [7, 14] }, atHand)).resolves.toEqual({ line: "7", part: null });
  expect(asked).toHaveLength(4);
});

test("while the room cannot be read the picked words are not given up", async () => {
  const { pickedAgain } = await room([[503, { outcome: "unavailable", when: "w", from, payload: null }]]);
  await expect(pickedAgain({ line: "7", part: [7, 14] }, [])).rejects.toMatchObject({ message: "unavailable" });
});

test("an answer to her that she calls rejected is looked up first, since she may have it from an earlier try", async () => {
  const rejected: [number, unknown] = [200, { outcome: "rejected", when: "w", from, payload: null }];
  const { send, asked } = await room([
    rejected, [200, { outcome: "ok", when: "w", from, payload: { id: "op", kind: "message", subject: "8", outcome: "complete", recorded_at: "w" } }],
    rejected, [200, { outcome: "nothing_found", when: "w", from, payload: null }],
    rejected, [503, { outcome: "unavailable", when: "w", from, payload: null }], rejected,
  ]);
  const reply = { ...said, answers: { line: "7", part: null } };
  await expect(send("a", reply)).resolves.toEqual({ outcome: "complete", line: "8" });
  expect(asked[1]!.url.pathname).toBe("/v1/intake/operations/op");
  await expect(send("a", reply)).resolves.toEqual({ outcome: "rejected" });
  await expect(send("a", reply)).rejects.toMatchObject({ message: "unavailable" });
  await expect(send("a", said)).resolves.toEqual({ outcome: "rejected" });
  expect(asked).toHaveLength(7);
});

test("an answer that never comes ends as none, so the message can be sent again", async () => {
  const patience = new AbortController();
  vi.spyOn(AbortSignal, "timeout").mockReturnValue(patience.signal);
  const { send } = await room([]);
  vi.stubGlobal("fetch", (_: Request, { signal }: RequestInit) => new Promise((_done, fail) => signal!.addEventListener("abort", () => fail(signal!.reason))));
  const sent = send("a", said);
  patience.abort(new DOMException("too long", "TimeoutError"));
  await expect(sent).rejects.toMatchObject({ name: "TimeoutError" });
});

test("one she would not take is refused, one she could not take may be sent again, and never in another's name", async () => {
  const { send, SignedOut } = await room([
    [200, { outcome: "denied", when: "w", from, payload: null }], [400, { error: "bad_request" }],
    [503, { outcome: "unavailable", when: "w", from, payload: null }], [403, { error: "different_person" }],
  ]);
  await expect(send("a", said)).resolves.toEqual({ outcome: "denied" });
  await expect(send("a", said)).resolves.toEqual({ outcome: "rejected" });
  await expect(send("a", said)).resolves.toEqual({ outcome: "unavailable" });
  await expect(send("a", said)).rejects.toBeInstanceOf(SignedOut);
});
