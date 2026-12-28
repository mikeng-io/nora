import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api } from "./client";
import { settled, submit } from "./submit";

type Reply = { status?: number; body?: object };
const sent: { id: string; kind: string; to: string; as: string }[] = [];
let replies: (Reply | "lost")[] = [];
beforeEach(() => {
  sent.length = 0;
  vi.spyOn(api, "POST").mockImplementation((async (to: string, { params, body }: { params: { header: Record<string, string> }; body: { id: string; kind: string } }) => {
    sent.push({ ...body, to, as: params.header["Nora-Person"]! });
    const reply = replies.shift()!;
    if (reply === "lost") throw new TypeError("no way to Nora");
    const { status = 200, body: said } = reply, response = new Response(null, { status });
    return status < 400 ? { data: said, response } : { error: said, response };
  }) as never);
});
afterEach(() => void vi.restoreAllMocks());

const done: Reply = { body: { outcome: "complete" } }, unsure: Reply = { status: 503, body: { outcome: "uncertain" } }, away: Reply = { status: 503, body: { outcome: "unavailable" } };
const end = (subject: string, who = "ines") => submit("/v1/management/operations", who, { kind: "end_session", subject }).catch(() => null);
const turn = (kind: "turn_on_recognition" | "turn_off_recognition", who: string) => submit("/v1/management/operations", who, { kind });
/** Which of what was sent bore the same id, by the first that did. */
const same = () => sent.map(({ id }) => sent.findIndex((s) => s.id === id));

test("the same asked again after no answer is the same operation, and after an answer it is a new one", async () => {
  replies = ["lost", away, done, { body: { outcome: "rejected", payload: { reason: "no_such_session" } } }, done];
  for (let i = 0; i < 5; i++) await end("a");
  expect(same()).toEqual([0, 0, 0, 3, 4]);
  expect(sent[0]).toMatchObject({ to: "/v1/management/operations", as: "ines", kind: "end_session", subject: "a" });
});

test("where Nora wrote down that it was not attempted it is known how it ended, so the same asked again is a new operation", async () => {
  const undone: Reply = { status: 503, body: { outcome: "unavailable", payload: { outcome: "unavailable" } } };
  replies = ["lost", undone, undone, done];
  for (let i = 0; i < 4; i++) await end("e");
  expect(same()).toEqual([0, 0, 2, 3]);
});

test("only the very same is: another thing, another person and two pressed at once are operations of their own", async () => {
  replies = ["lost", "lost", "lost", done, done];
  await end("b");
  await end("c");
  await end("b", "theo");
  await Promise.all([end("b"), end("b")]);
  expect(same()).toEqual([0, 1, 2, 0, 4]);
});

test("what waits for proof goes on as the same operation", async () => {
  replies = [{ status: 403, body: { error: "fresh_proof_required", step: "sign_in" } }, done];
  expect(await turn("turn_on_recognition", "mei")).toEqual({ outcome: "denied", reason: "needs_proof", step: "sign_in" });
  expect(await turn("turn_on_recognition", "mei")).toEqual({ outcome: "complete" });
  expect(same()).toEqual([0, 0]);
});

test("what was refused for want of a second factor was not written down, so it is still the same operation; any other refusal ends it", async () => {
  const give = () => submit("/v1/management/operations", "ines", { kind: "grant", their_proofs: null, effect: "allow", subject: "mei", actions: ["speak"], resource: "room", revision: "nothing" }), no = (reason: string): Reply => ({ body: { outcome: "denied", payload: { reason } } });
  replies = [no("no_second_factor"), no("not_allowed"), done];
  for (let i = 0; i < 3; i++) await give();
  expect(same()).toEqual([0, 0, 2]);
});

test("an unanswered off is not taken for the one that is asked after it was turned on again", async () => {
  replies = ["lost", done, done];
  await turn("turn_off_recognition", "ravi").catch(() => null);
  await turn("turn_on_recognition", "ravi");
  await turn("turn_off_recognition", "ravi");
  expect(same()).toEqual([0, 1, 2]);
});

test("a look is the same operation only while no other was asked for after it", async () => {
  const wear = (hue: number) => submit("/v1/management/operations", "ines", { kind: "profile", look: { hue, shape: null, eyes: null, mouth: null } }).catch(() => null);
  replies = ["lost", "lost", away, done, "lost", done, done];
  for (const hue of [10, 10, 20, 10, 10, 20, 10]) await wear(hue);
  expect(same()).toEqual([0, 0, 2, 3, 4, 5, 6]);
});

test("where the record can stay open for good, one that Nora twice cannot tell of is let go, so that it can still be done", async () => {
  replies = [unsure, unsure, done];
  for (let i = 0; i < 3; i++) await end("d");
  expect(same()).toEqual([0, 0, 2]);
});

test("a song or a belief that Nora cannot tell of stays the same operation until she can", async () => {
  replies = [unsure, unsure, unsure, done, unsure, unsure, done];
  for (let i = 0; i < 4; i++) await submit("/v1/music/operations", "ines", { kind: "add", unit: "u", subject: "s" });
  for (let i = 0; i < 3; i++) await submit("/v1/intake/operations", "ines", { kind: "dispute", unit: "u", subject: "tea" });
  expect(same()).toEqual([0, 0, 0, 0, 4, 4, 4]);
});

test("what was seen done though it was not answered is a new operation when it is asked again", async () => {
  replies = [unsure, done];
  await submit("/v1/music/operations", "ines", { kind: "add", unit: "u", subject: "t" });
  settled("/v1/music/operations", "ines", { subject: "t", unit: "u", kind: "add" });
  await submit("/v1/music/operations", "ines", { kind: "add", unit: "u", subject: "t" });
  expect(same()).toEqual([0, 1]);
});
