import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { HealthPart, Interruption } from "../api/proposed";
import { q } from "../api/queries";
import { nowMs } from "../now";
import { session } from "../shell/session";
import { dayLabel } from "../time";
import { Lamp, Status } from "./Status";

const past = vi.hoisted(() => ({ of: (_: string): unknown => null }));
vi.mock("../api/proposed", async (real) => ({ ...(await real<object>()), proposed: { interruptions: async (id: string) => past.of(id) } }));
vi.mock("../thread/Rosette", () => ({ Rosette: () => null }));

const ago = (minutes: number) => new Date(nowMs() - minutes * 60_000).toISOString();
const part = (id: string, more: Partial<HealthPart> = {}): HealthPart => ({ id, state: "ok", reason: null, since: null, last_event_at: ago(5), recorded_since: ago(60 * 24 * 30), ...more });
const read = (items: Interruption[], complete = true, when = ago(0)) => ({ outcome: "ok", when, payload: { items, complete } });

let root: Root, box: HTMLElement;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  past.of = () => read([]);
  // Nothing is read before somebody is known to be signed in.
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, may_manage: true, operator: false } });
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
});
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals(); });
async function show(parts: HealthPart[], when = ago(0)) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // A page that stands already keeps what it read before.
  await act(async () => root.unmount());
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={client}><Status read={{ outcome: "ok", when, payload: parts }} /></QueryClientProvider>));
  // What was read is told to the page a moment after it came.
  await vi.waitFor(async () => { await act(async () => { await new Promise((r) => setTimeout(r)); }); expect(client.isFetching()).toBe(0); });
}
const said = (id: string) => box.querySelector(`[data-part="${id}"]`)!.textContent;
const head = () => [...box.querySelectorAll("header h2, header p")].map((el) => el.textContent);

test("it says first what is wrong, all of it, and that all is well only when all is", async () => {
  await show([part("platform.signal"), part("model")]);
  expect(head()).toEqual(["All of Nora works."]);
  await show([part("platform.signal", { state: "unavailable" }), part("social", { state: "degraded" }), part("computer", { state: "unknown" }), part("model"), part("files")]);
  expect(head()).toEqual(["Signal is down.", "Social reading is slow. Her computer can't be checked. The other 2 parts work."]);
  await show([part("computer", { state: "unknown" })]);
  expect(head()).toEqual(["Her computer can't be checked.", ""]);
  await show([part("platform.signal", { state: "unavailable" }), part("platform.whatsapp", { state: "unavailable" }), part("model", { state: "unavailable" }), part("files")]);
  expect(head()[0]).toBe("Signal, WhatsApp, and her AI model are down.");
  await show([part("platform.signal", { state: "unknown" }), part("model", { state: "unknown" })]);
  expect(head()).toEqual(["Nothing can be checked.", ""]);
});

test("where there is no part, nothing is said to work", async () => {
  const lamp = async (parts: HealthPart[]) => { await act(async () => root.render(<Lamp read={{ outcome: "ok", when: ago(0), payload: parts }} />)); return box.querySelector(".lamp")?.getAttribute("aria-label"); };
  expect([await lamp([]), await lamp([part("model")])]).toEqual([undefined, "All of Nora works."]);
});

test("a fault is said by what it means for people, and why only where that is known", async () => {
  await show([part("platform.whatsapp", { state: "unavailable", reason: "signed_out", since: ago(47) }), part("platform.signal", { state: "unavailable" }), part("positions", { state: "degraded", reason: "behind" }), part("tomorrow", { state: "unavailable" })]);
  expect(said("platform.whatsapp")).toContain("What is written on WhatsApp doesn't reach her, and she can't answer there. Its account was signed out, so whoever runs Nora has to pair it again.");
  expect(said("platform.whatsapp")).toContain("Down for 47 minutes");
  expect(said("platform.signal")).toMatch(/she can't answer there\.Down/);
  expect(said("positions")).toContain("It works late, or only in part. It is catching up");
  expect(said("tomorrow")).toContain("It isn't doing its work.");
});

test("a quiet part is well, and an answer that has grown old leaves nothing said to work", async () => {
  await show([part("platform.signal", { last_event_at: ago(60 * 9) })]);
  expect(said("platform.signal")).toContain("Last active 9 hours ago.Works");
  await show([part("platform.signal")], ago(12));
  expect(said("platform.signal")).toContain("Nobody can say whether it works.Not checked for 12 minutes");
  expect(head()[0]).toBe("Signal can't be checked.");
  await show([part("platform.signal")], ago(60 * 48));
  expect(said("platform.signal")).toContain("Not checked for 2 days");
});

test("what is on screen stops saying that it works when nothing new comes for some minutes", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  try {
    await show([part("platform.signal")]);
    expect(said("platform.signal")).toContain("Works");
    let asked = 0;
    past.of = () => { asked++; return read([]); };
    await act(async () => { vi.advanceTimersByTime(6 * 60_000); });
    expect(said("platform.signal")).toMatch(/Not checked for \d+ minutes/);
    // The days before are read again now and then as well.
    expect(asked).toBeGreaterThan(0);
  } finally { vi.useRealTimers(); }
});

test("a part lists what was interrupted, and says from when on it was measured and when that cannot be read", async () => {
  past.of = (id) => ({
    model: read([{ state: "unavailable", reason: "not_answering", from: ago(50), until: null }, { state: "degraded", reason: null, from: ago(60 * 24 * 9), until: ago(60 * 24 * 9 - 30) }], false),
    social: { outcome: "unavailable", when: "w", payload: null },
  })[id] ?? read([]);
  await show([part("model", { state: "unavailable" }), part("social"), part("files"), part("computer", { recorded_since: null })]);
  expect(said("model")).toMatch(/Since .*Down, 50 minutes, it did not answer.* to .*Slow, 30 minutes/);
  expect(said("model")).toContain("There is more than could be shown here.");
  expect(said("social")).toContain("What happened before can't be read right now.");
  expect(said("files")).toContain("Nothing was interrupted since");
  expect(said("computer")).toContain("Nobody has measured it yet.");
  // Cut short, the answer still tells since when there is a record, and not that it begins with its last row.
  expect(said("model")).toContain(`Measured since ${dayLabel(nowMs() - 30 * 24 * 60 * 60_000)}.`);
  // Only what was measured has stitches; what could not be read has not a single one that says it worked.
  const sewn = (id: string) => box.querySelector(`[data-part="${id}"] .seam [data-state=ok]`)!.getAttribute("d")!.split("M").length - 1;
  expect([sewn("files"), sewn("social"), sewn("computer")]).toEqual([sewnFrom(30), 0, 0]);
});

test("whether her parts work is asked again every minute or so", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  try {
    let asked = 0;
    const client = new QueryClient(), Asks = () => { useQuery({ ...q.health, queryFn: async () => { asked++; return { outcome: "ok" as const, when: "w", payload: [] }; } }); return null; };
    await act(async () => root.render(<QueryClientProvider client={client}><Asks /></QueryClientProvider>));
    await act(async () => { vi.advanceTimersByTime(2 * 60_000); });
    expect(asked).toBeGreaterThan(1);
  } finally { vi.useRealTimers(); }
});

/** The days of which most was measured, with a record that begins so many days ago at this hour. */
const sewnFrom = (n: number) => n + Number(new Date(nowMs()).getHours() < 12);

test("that nothing was interrupted is said only of a part that works, and by an answer that is not old", async () => {
  past.of = (id) => read([], id !== "voice", ago(id === "files" ? 60 * 24 * 2 : 0));
  await show([part("model", { state: "unavailable", since: ago(2) }), part("files"), part("voice"), part("social")]);
  expect([said("model"), said("files"), said("voice")].filter((text) => text!.includes("Nothing was interrupted"))).toEqual([]);
  expect(said("files")).toContain("Measured since");
  expect(said("social")).toContain("Nothing was interrupted since");
  // Nor is what was still so in an old answer counted on until now.
  past.of = () => read([{ state: "unavailable", reason: null, from: ago(60 * 50), until: null }], true, ago(60 * 48));
  await show([part("sign_in")]);
  expect(said("sign_in")).toMatch(/Since [^,]+, [\d:]+Down/);
  expect(said("sign_in")).not.toContain("days");
});

test("the days end with the answer they are drawn from", async () => {
  const sewn = async (when: string) => {
    past.of = () => read([], true, when);
    await show([part("model")]);
    return box.querySelector("[data-part=model] .seam [data-state=ok]")!.getAttribute("d")!.split("M").length - 1;
  };
  expect(await sewn(ago(60 * 48))).toBeLessThan(await sewn(ago(0)));
});
