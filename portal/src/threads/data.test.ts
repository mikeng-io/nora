import { expect, test } from "vitest";
import type { ThreadItem } from "../api/client";
import { stepsAhead } from "./data";

const step = (id: string, at: string | null, text: string | null = id) => ({ id, text, people: [], next_delivery_at: at });
const thread = (id: string, next: ThreadItem["next"]): ThreadItem => ({
  id, anchor: id, unit: "u", kind: "situation", state: "open", text: id, people: [], room: null, next, changed_at: "2026-12-20T00:00:00Z",
  asserted_at: null, ended_at: null, ending: null, items_since: null, next_delivery_at: null, reasoning: null, stoppable: false, stopped: false,
});

test("what Nora will do is in order across threads, without what has no time or is past", () => {
  const threads = [
    thread("dinner", [step("late", "2026-12-20T20:00:00Z"), step("past", "2026-12-20T09:00:00Z")]),
    thread("walk", [step("soon", "2026-12-20T12:00:00Z", null), step("unplanned", null)]),
  ];
  expect(stepsAhead(threads, Date.parse("2026-12-20T10:00:00Z")).map((s) => [s.thread.id, s.id])).toEqual([["walk", "soon"], ["dinner", "late"]]);
});
