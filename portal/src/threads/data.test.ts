import { expect, test } from "vitest";
import type { ThreadItem } from "../api/client";
import { inTime, stepsAhead, stepsOf } from "./data";

const step = (id: string, at: string | null, text: string | null = id) => ({ id, text, people: [], next_delivery_at: at, thread: null });
const thread = (id: string, next: ThreadItem["next"]): ThreadItem => ({
  id, anchor: id, unit: "u", whose: "people", sort: null, parts: [], kind: "situation", state: "open", text: id, title: null, summary: null, since: null, until: null, people: [], room: null, next, changed_at: "2026-12-20T00:00:00Z",
  asserted_at: null, ended_at: null, changed_by: null, ending: null, items_since: null, next_delivery_at: null, reasoning: null, stoppable: false, stopped: false, event: null, owed: null, offer: null, picture: null,
});

test("what Nora will do is in order across threads, without what has no time or is past", () => {
  const threads = [
    thread("dinner", [step("late", "2026-12-20T20:00:00Z"), step("past", "2026-12-20T09:00:00Z")]),
    thread("walk", [step("soon", "2026-12-20T12:00:00Z", null), step("unplanned", null)]),
  ];
  expect(stepsAhead(threads, Date.parse("2026-12-20T10:00:00Z")).map((s) => [s.thread.id, s.id])).toEqual([["walk", "soon"], ["dinner", "late"]]);
});

const NOW = Date.parse("2026-12-20T10:00:00Z");

test("a thread that is due by itself, a reminder with no steps, is told among what comes next by its own sentence", () => {
  const passport = { ...thread("passport", []), next_delivery_at: "2026-12-21T09:00:00Z" };
  expect(stepsAhead([passport, thread("walk", [step("soon", "2026-12-20T12:00:00Z")])], NOW).map((s) => s.text)).toEqual(["soon", "passport"]);
  expect(stepsOf(passport, NOW)).toEqual([{ id: "passport", text: null, note: null, at: "2026-12-21T09:00:00Z", own: true, thread: null }]);
});

test("a thread's steps come in the order of time, and one whose time has passed is still to be done", () => {
  const dinner = { ...thread("dinner", [step("late", "2026-12-20T20:00:00Z"), step("overdue", "2026-12-20T09:00:00Z"), step("soon", "2026-12-20T12:00:00+00:00")]), next_delivery_at: "2026-12-20T09:30:00Z" };
  expect(stepsOf(dinner, NOW).map((s) => [s.id, s.at])).toEqual([["soon", "2026-12-20T12:00:00+00:00"], ["late", "2026-12-20T20:00:00Z"], ["dinner", null], ["overdue", null]]);
  expect(stepsOf({ ...thread("passport", []), next_delivery_at: "2026-12-20T09:30:00Z" }, NOW)).toEqual([{ id: "passport", text: null, note: null, at: null, own: true, thread: null }]);
});

test("rows are put in the order of time whatever way it is written, and those without one last", () => {
  expect(inTime([null, "2026-12-20T18:00:00+08:00", "2026-12-20T09:00:00Z"], (at) => at)).toEqual(["2026-12-20T09:00:00Z", "2026-12-20T18:00:00+08:00", null]);
});
