import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { main, open } from "./inTest";

const lines = () => [...main().querySelectorAll(".cp-acts > li")].map((li) => [li.querySelector("b")!.textContent, li.querySelector(".small")!.textContent, li.querySelector("a")!.getAttribute("href")]);
const may = (...actions: string[]) => (all: Place[]) => all.map((p) => (p.kind === "instance" ? { ...p, actions: actions as Place["actions"] } : p));

test("everybody who looks after the whole of Nora is named with what they hold, and is changed where they were given it", async () => {
  await open("instance");
  expect(lines()).toEqual([
    ["You", "All of it", "/panel/people"],
    ["Theo", "Change how Nora works", "/panel/people"],
    ["Let somebody else look after it", "Open somebody under People. What of Nora they look after stands there.", "/panel/people"],
  ]);
  expect(main().querySelectorAll("button, [role=switch]")).toHaveLength(0);
});

test("who looks after her is not asked by somebody who may not choose it, and the rest of the page is there", async () => {
  const asked: string[] = [];
  await open("instance", { places: may("manage_settings"), real: (url) => { asked.push(url.pathname); return null; } });
  expect([lines(), asked.includes("/v1/management/subjects"), main().textContent!.includes("8.1.0")]).toEqual([[], false, true]);
});

test("a Nora who does not know the action over rooms is not asked for it, for she would refuse the whole question", async () => {
  const asked: string[][] = [], real = (url: URL) => { if (url.pathname === "/v1/management/subjects") asked.push(url.searchParams.getAll("action")); return null; };
  await open("instance", { places: (all) => all.map((p) => ({ ...p, actions: p.actions.filter((a) => (a as string) !== "manage_rooms") })), real });
  expect(asked).toEqual([["manage_members", "manage_grants", "manage_settings", "manage_credentials", "delegate"]]);
  // Whoever holds all that she knows holds all of it.
  expect(lines()[0]!.slice(0, 2)).toEqual(["You", "All of it"]);
});

test("that nobody can be read is said, and is not that nobody looks after her", async () => {
  await open("instance", { real: (url) => (url.pathname === "/v1/management/subjects" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  await vi.waitFor(() => expect(main().querySelector(".note.bad, [role=alert], .note")).not.toBeNull());
  expect(lines()).toEqual([]);
});
