import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { demo } from "../api/demo";
import { q } from "../api/queries";
import { ok, page } from "../api/sample/common";
import { Refused, SignedOut, Unavailable, Unserved } from "../api/client";
import { healthList, interruptionList } from "../api/sample/health";
import { nowMs } from "../now";
import { session } from "../shell/session";
import { dayLabel, hourMinute } from "../time";
import { Lamp } from "./Lamp";
import { Status } from "./Status";
import StatusPage from "./StatusPage";
import type { Interruption, Past } from "./before";
import { herState, type HealthPart } from "./vitals";
import { onceDone } from "../testWait";

const past = vi.hoisted(() => ({ of: (_: string): unknown => null }));
vi.mock("../api/sample/health", async (real) => { const its = await real<typeof import("../api/sample/health")>(); return { ...its, healthList: vi.fn(its.healthList), interruptionList: vi.fn((id: string) => past.of(id)) }; });
vi.mock("../thread/Rosette", () => ({ Rosette: () => null }));
vi.mock("@tanstack/react-router", async (real) => ({ ...(await real<typeof import("@tanstack/react-router")>()), Link: ({ to, params, children, className }: { to: string; params?: Record<string, string>; children: ReactNode; className?: string }) => <a href={params ? to.replace(/\$(\w+)/g, (_, key: string) => encodeURIComponent(params[key] ?? "")) : to} className={className}>{children}</a> }));

const ago = (minutes: number) => new Date(nowMs() - minutes * 60_000).toISOString();
const part = (id: string, more: Partial<HealthPart> = {}): HealthPart => ({ id, state: "ok", reason: null, since: null, last_event_at: null, first_recorded_at: ago(60 * 24 * 30), ...more });
/** What is told of the days before, for the time until `told`. */
const read = (items: Interruption[], told = ago(0), since = ago(60 * 24 * 90)) => ok({ ...page(items, "newest"), covers: { since, until: told } }, told);
const nothing = { outcome: "nothing_found", when: "w", payload: null };

let root: Root, box: HTMLElement;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  past.of = () => read([]);
  // Nothing is read before somebody is known to be signed in.
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" } } });
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
});
afterEach(async () => { await act(async () => { root.unmount(); demo.manages.set(true); }); vi.mocked(interruptionList).mockClear(); box.remove(); vi.unstubAllGlobals(); });
async function show(parts: HealthPart[], when = ago(0)) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // The frame knows by then whether they look after anything. A page that stands already keeps what it read before.
  await client.prefetchQuery(q.places);
  await act(async () => root.unmount());
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={client}><Status read={ok(page(parts, "id"), when)} /></QueryClientProvider>));
  // What was read is told to the page a moment after it came.
  await vi.waitFor(async () => { await act(async () => { await new Promise((r) => setTimeout(r)); }); expect(client.isFetching()).toBe(0); });
}
const said = (id: string) => box.querySelector(`[data-part="${id}"]`)!.textContent;
const head = () => [...box.querySelectorAll("header h2, header p")].map((el) => el.textContent);

test("it says first what is wrong, all of it, and that all is well only of what is checked", async () => {
  await show([part("platform.signal"), part("model")]);
  expect(head()).toEqual(["Every part here works."]);
  // Without her model nobody knows whether she can answer.
  const unasked = "Whether her AI model answers is not checked.";
  await show([part("platform.signal"), part("messages")]);
  expect(head()).toEqual(["Every part here works.", unasked]);
  const cut = "What is written on Signal doesn't reach her, and she can't answer there.";
  await show([part("platform.signal", { state: "unavailable" }), part("messages")]);
  expect(head()).toEqual(["Signal is down.", cut, `1 of 2 parts work. ${unasked}`]);
  await show([part("platform.signal", { state: "unavailable" }), part("social", { state: "degraded" }), part("computer", { state: "unknown" }), part("model"), part("files")]);
  expect(head()).toEqual(["Signal is down.", cut, "Social reading is slow. Her computer can't be checked. 2 of 5 parts work."]);
  await show([part("model", { state: "unknown" })]);
  expect(head()).toEqual(["Her AI model can't be checked.", "Nobody can say whether it works.", ""]);
  // What several faults mean stands beside each of them.
  await show([part("platform.signal", { state: "unavailable" }), part("platform.discord", { state: "unavailable" }), part("model", { state: "unavailable" }), part("files")]);
  expect(head()).toEqual(["Signal, Discord, and her AI model are down.", "1 of 4 parts work."]);
  await show([part("platform.signal", { state: "unknown" }), part("model", { state: "unknown" })]);
  expect(head()).toEqual(["Nothing can be checked.", ""]);
});

test("until the first message after a start it is no fault that nothing is known of her model, and it is not said to work", async () => {
  const model = part("model", { state: "unknown", reason: "not_asked", since: null }), first = "Whether her AI model answers shows with the next message to her.";
  await show([model, part("messages"), part("platform.signal")]);
  expect([head(), [...box.querySelectorAll('[data-part="model"] :is(.says, .how)')].map((s) => s.textContent)]).toEqual([["Nothing here is wrong.", `${first} 2 of 3 parts work.`], ["Her AI modelThe next message to her shows whether it works.", "Not checked"]]);
  expect(box.querySelector("header h2 button")).toBeNull();
  // Beside a fault it comes last, and is not counted as one.
  await show([model, part("messages"), part("files", { state: "unavailable" })]);
  expect(head()).toEqual(["File storage is down.", "Pictures and documents can't be opened or kept.", `${first} 1 of 3 parts work.`]);
  // Without that reason it was asked, and nobody can tell how it is.
  await show([part("model", { state: "unknown" }), part("messages")]);
  expect(head()).toEqual(["Her AI model can't be checked.", "Nobody can say whether it works.", "1 of 2 parts work."]);
});

test("why she has no answer from her model is said to whoever is told it", async () => {
  const why = async (reason: HealthPart["reason"]) => { await show([part("model", { state: "unavailable", reason }), part("messages")]); return head().slice(0, 2); }, CANT = "Whatever she hears, she can't answer.";
  expect(await why("no_model")).toEqual(["Her AI model is down.", `${CANT} Nobody has chosen a model for her.`]);
  // Nothing mends it but another key, so it is said to need somebody.
  expect(await why("refused")).toEqual(["Her AI model needs you.", `${CANT} The provider turns her key away: the key is no longer valid, it may not be used for this, or the account has run out of credit.`]);
  expect(await why(null)).toEqual(["Her AI model is down.", CANT]);
});

test("how she is comes from her model and her work on messages, whichever are there, and is not guessed", () => {
  const her = (parts: HealthPart[], more: Partial<Parameters<typeof herState>[0]> = {}, when = ago(0)) => herState({ data: ok(page(parts, "id"), when), error: null, ...more }, nowMs());
  const down = { state: "unavailable" } as const, unasked = { state: "unknown", reason: "not_asked" } as const, unknown = { state: "unknown" } as const;
  expect([her([part("model"), part("messages")]), her([part("messages")]), her([part("model", { state: "degraded" }), part("files", down)])]).toEqual(["awake", "awake", "awake"]);
  expect([her([part("model", down), part("messages")]), her([part("model", unasked), part("messages", down)])]).toEqual(["unavailable", "unavailable"]);
  // She runs and takes messages, and since she started nobody has had an answer yet.
  expect(her([part("model", unasked), part("messages")])).toBe("fresh");
  // Neither part, one that nobody can tell of, and an answer that grew old.
  expect([her([part("files")]), her([part("model", unknown), part("messages")]), her([part("model", unasked), part("messages", unknown)]), her([part("model", unasked), part("messages")], {}, ago(12)), her([part("model")], {}, ago(12))]).toEqual(["unknown", "unknown", "unknown", "unknown", "unknown"]);
  const none = { data: undefined };
  expect([her([part("model")], { error: new Unavailable() }), her([], { ...none, error: new Unavailable() })]).toEqual(["silent", "silent"]);
  // That she cannot tell is an answer.
  expect([her([part("model")], { error: new Unavailable("w") }), her([], { ...none, error: new Unavailable("w") })]).toEqual(["unknown", "unknown"]);
  expect([her([], { ...none, error: new Unserved() }), her([], none)]).toEqual(["unknown", null]);
});

test("beside other pages a mark says what is wrong, and there is none while all is well or nothing is known", async () => {
  const lamp = async (parts: HealthPart[], when = ago(0)) => {
    vi.mocked(healthList).mockReturnValueOnce(ok(page(parts, "id"), when));
    await act(async () => root.unmount());
    root = createRoot(box);
    // What was read once is what the mark shows; read again it would be the sample's own.
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    await client.prefetchQuery(q.health);
    await act(async () => root.render(<QueryClientProvider client={client}><Lamp /></QueryClientProvider>));
    const mark = box.querySelector<HTMLElement>(".lamp");
    return mark && [mark.dataset.state, mark.getAttribute("aria-label")];
  };
  expect([await lamp([]), await lamp([part("model")])]).toEqual([null, null]);
  // That nothing at all can be told is no news of any part, however it comes about.
  expect([await lamp([part("model", { state: "unknown" }), part("files", { state: "unknown" })]), await lamp([part("model", { state: "unavailable" })], ago(12))]).toEqual([null, null]);
  expect(await lamp([part("model", { state: "unknown", reason: "not_asked" }), part("messages")])).toBeNull();
  expect(await lamp([part("model"), part("files", { state: "degraded" })])).toEqual(["degraded", "File storage is slow."]);
  expect(await lamp([part("model"), part("files", { state: "unknown" })])).toEqual(["unknown", "File storage can't be checked."]);
  expect(await lamp([part("model"), part("files", { state: "degraded" }), part("messages", { state: "unavailable" })])).toEqual(["unavailable", "Message handling is down."]);
  expect(await lamp([part("model"), part("platform.whatsapp", { state: "unavailable", reason: "signed_out" })])).toEqual(["unavailable", "WhatsApp needs you."]);
});

test("the days before have their scale and a key, for whoever sees them and nobody else", async () => {
  const told = () => [...box.querySelectorAll(".scale span, .sewn span")].map((e) => e.textContent);
  await show([part("messages")]);
  expect(told()).toEqual(["Worked that day", "Slow, or away for a while", "Down", "Not measured", "90 days ago", "Today"]);
  past.of = () => nothing;
  await show([part("messages")]);
  expect(told()).toEqual([]);
});

test("each part ends in a thread of its state where the page is too narrow for the whole of it, whoever looks", async () => {
  for (const manages of [true, false]) {
    demo.manages.set(manages);
    await show((["ok", "degraded", "unavailable", "unknown"] as const).map((state, i) => part(`part-${i}`, { state })));
    const ends = [...box.querySelectorAll<SVGPathElement>("[data-part] > .stub path")];
    expect(ends.map((e) => e.dataset.state)).toEqual(["ok", "degraded", "unavailable", "unknown"]);
    expect(new Set(ends.slice(0, 3).map((e) => e.getAttribute("d"))).size).toBe(3);
  }
});

test("a fault is said by what it means for people, and why only where that is known", async () => {
  await show([part("platform.whatsapp", { state: "unavailable", reason: "signed_out", since: ago(47) }), part("platform.signal", { state: "unavailable" }), part("positions", { state: "degraded", reason: "behind" }), part("tomorrow", { state: "unavailable" })]);
  expect(said("platform.whatsapp")).toContain("What is written on WhatsApp doesn't reach her, and she can't answer there. Its account was signed out. Connect it again to have it back.");
  expect(said("platform.whatsapp")).toContain("Needs you, down for 47 minutes");
  expect(said("platform.signal")).toMatch(/she can't answer there\.Down/);
  expect(said("positions")).toContain("It works late, or only in part. It is catching up");
  expect(said("tomorrow")).toContain("It isn't doing its work.");
});

test("a quiet part is well, and an answer that has grown old leaves nothing said to work", async () => {
  await show([part("platform.signal")]);
  expect(said("platform.signal")).toMatch(/^SignalWorks/);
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
    model: read([{ state: "unavailable", reason: "not_answering", since: ago(50), until: null }, { state: "degraded", reason: null, since: ago(60 * 24 * 9), until: ago(60 * 24 * 9 - 30) }]),
    social: { outcome: "unavailable", when: "w", payload: null },
  })[id] ?? read([]);
  await show([part("model", { state: "unavailable" }), part("social"), part("files"), part("computer", { first_recorded_at: null })]);
  expect(said("model")).toMatch(/Since .*Down, 50 minutes, it did not answer.* to .*Slow, 30 minutes/);
  expect(said("social")).toContain("What happened before can't be read right now.");
  expect(said("files")).toContain("Nothing was interrupted since");
  expect(said("computer")).toContain("Nobody has measured it yet.");
  expect(said("model")).toContain(`Measured since ${dayLabel(nowMs() - 30 * 24 * 60 * 60_000)}.`);
  // Only what was measured has stitches; what could not be read has not a single one that says it worked.
  const sewn = (id: string) => box.querySelector(`[data-part="${id}"] .seam [data-state=ok]`)!.getAttribute("d")!.split("M").length - 1;
  expect([sewn("files"), sewn("social"), sewn("computer")]).toEqual([sewnFrom(30), 0, 0]);
});

test("whether her parts work is asked again every minute or so", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  try {
    let asked = 0;
    const client = new QueryClient(), Asks = () => { useQuery({ ...q.health, queryFn: async () => { asked++; return ok(page([], "id")); } }); return null; };
    await act(async () => root.render(<QueryClientProvider client={client}><Asks /></QueryClientProvider>));
    await act(async () => { vi.advanceTimersByTime(2 * 60_000); });
    expect(asked).toBeGreaterThan(1);
  } finally { vi.useRealTimers(); }
});

/** The days of which most was measured, with a record that begins so many days ago at this hour. */
const sewnFrom = (n: number) => n + Number(new Date(nowMs()).getHours() < 12);

test("that nothing was interrupted is said only of a part that works, and by an answer that is not old", async () => {
  past.of = (id) => read([], ago(id === "files" ? 60 * 24 * 2 : 0));
  await show([part("model", { state: "unavailable", since: ago(2) }), part("files"), part("social")]);
  expect([said("model"), said("files")].filter((text) => text!.includes("Nothing was interrupted"))).toEqual([]);
  expect(said("files")).toContain("Measured since");
  expect(said("social")).toContain("Nothing was interrupted since");
  // Nor is what was still so in an old answer counted on until now.
  past.of = () => read([{ state: "unavailable", reason: null, since: ago(60 * 50), until: null }], ago(60 * 48));
  await show([part("sign_in")]);
  expect(said("sign_in")).toMatch(/Since [^,]+, [\d:]+Down/);
  expect(box.querySelector(".gaps")!.textContent).not.toContain("days");
});

test("the days end with the answer they are drawn from", async () => {
  const sewn = async (when: string) => {
    past.of = () => read([], when);
    await show([part("model")]);
    return box.querySelector("[data-part=model] .seam [data-state=ok]")!.getAttribute("d")!.split("M").length - 1;
  };
  expect(await sewn(ago(60 * 48))).toBeLessThan(await sewn(ago(0)));
});

test("whoever looks after nothing is shown how each part is and never that there is more", async () => {
  demo.manages.set(false);
  past.of = () => nothing;
  await show([part("platform.whatsapp", { state: "unavailable", since: ago(47), first_recorded_at: null }), part("positions", { state: "unavailable", first_recorded_at: null }), part("messages", { first_recorded_at: null })]);
  expect([said("platform.whatsapp"), said("positions"), said("messages")]).toEqual([
    "WhatsAppWhat is written on WhatsApp doesn't reach her, and she can't answer there.Down for 47 minutes",
    "LocationShe doesn't know where anybody is now.Down", "Message handlingWorks",
  ]);
  expect([box.querySelectorAll("details, .seam, .note, .fuller").length, vi.mocked(interruptionList).mock.calls]).toEqual([0, []]);
});

test("whoever may manage is told that others see less, once Nora has answered as to one who may", async () => {
  await show([part("messages")]);
  expect(box.querySelector(".fuller")?.textContent).toContain("you see more than others do");
  // The portal took them for somebody who may manage, and Nora does not.
  past.of = () => nothing;
  await show([part("messages")]);
  expect([box.querySelectorAll("details, .fuller").length, said("messages")]).toEqual([0, "Message handlingWorks"]);
  // The days before cannot be read, and what is on the page is still more than others see.
  past.of = () => ({ outcome: "unavailable", when: "w", payload: null });
  await show([part("messages")]);
  expect(box.querySelectorAll(".fuller").length).toBe(1);
  // Once she has answered of one that there is nothing to tell them, it is not said.
  past.of = (id) => (id === "files" ? nothing : { outcome: "unavailable", when: "w", payload: null });
  await show([part("messages"), part("files")]);
  expect(box.querySelectorAll(".fuller").length).toBe(0);
});

test("since when a state holds that is older than a day is told by the days before, unless it began before those", async () => {
  const down = part("model", { state: "unavailable", first_recorded_at: ago(60 * 24 * 400) }), going = (since: string, state: Interruption["state"] = "unavailable"): Interruption => ({ state, reason: null, since, until: null });
  past.of = () => read([going(ago(60 * 24 * 3))]);
  await show([down]);
  expect(said("model")).toContain("Down for 3 days");
  past.of = () => read([going(ago(60 * 24 * 90))]);
  await show([down]);
  expect(said("model")).toMatch(/can't answer\.Down(?! for)/);
  // One of another state is not the one that holds now.
  past.of = () => read([going(ago(60 * 24 * 3), "degraded")]);
  await show([down]);
  expect(said("model")).toMatch(/can't answer\.Down(?! for)/);
});

test("what goes back further than is told has neither a beginning nor a length, and nothing is promised of the time before", async () => {
  const edge = ago(60 * 24 * 90), day = dayLabel(Date.parse(edge)), long = part("files", { first_recorded_at: ago(60 * 24 * 400) }), ended = ago(60 * 24 * 88);
  const gaps = async (one: HealthPart, items: Interruption[], since = edge) => { past.of = () => read(items, ago(0), since); await show([one]); return [...box.querySelectorAll(".gaps li, .gaps > p")].map((e) => e.textContent); };
  const gap = (since: string, until: string | null): Interruption => ({ state: "unavailable", reason: null, since, until });
  expect(await gaps(long, [])).toEqual([`Nothing was interrupted since ${day}, which is as far back as this goes.`]);
  expect(await gaps({ ...long, state: "unavailable" }, [gap(edge, null)])).toEqual([`Since ${day} or beforeDown`, `This goes back to ${day}.`]);
  expect(await gaps(long, [gap(edge, ended)])).toEqual([`${day} or before, to ${dayLabel(Date.parse(ended))}, ${hourMinute(Date.parse(ended))}Down`, `This goes back to ${day}.`]);
  // Where measuring itself began, that is the beginning.
  const born = ago(60 * 24 * 30);
  expect(await gaps(part("files", { state: "unavailable", first_recorded_at: born }), [gap(born, null)], born)).toEqual([`Since ${dayLabel(Date.parse(born))}, ${hourMinute(Date.parse(born))}Down, 30 days`, `Measured since ${dayLabel(Date.parse(born))}.`]);
  expect(said("files")).toContain("Down for 30 days");
});

test("once a part is in another state its days before are read again", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), files = (state: HealthPart["state"]) => <QueryClientProvider client={client}><Status read={ok(page([part("files", { state })], "id"), ago(0))} /></QueryClientProvider>;
  await client.prefetchQuery(q.places);
  past.of = () => read([{ state: "unavailable", reason: null, since: ago(50), until: null }]);
  await act(async () => root.render(files("unavailable")));
  await vi.waitFor(() => onceDone(() => expect(said("files")).toContain("Down, 50 minutes")));
  past.of = () => read([{ state: "unavailable", reason: null, since: ago(50), until: ago(1) }]);
  await act(async () => root.render(files("ok")));
  await vi.waitFor(() => onceDone(() => expect(said("files")).toContain("Down, 49 minutes")));
});

test("the sample tells whoever looks after nothing no more than Nora does, and no days that were not recorded", async () => {
  const told = () => healthList().payload!.items, days = (id: string) => (interruptionList(id) as { payload: Past }).payload;
  vi.mocked(interruptionList).mockImplementation((await vi.importActual<typeof import("../api/sample/health")>("../api/sample/health")).interruptionList);
  expect(told().map((p) => p.id)).toContain("activity");
  expect(told().some((p) => p.reason)).toBe(true);
  for (const { id, first_recorded_at } of told()) {
    const { items, covers } = days(id), first = Date.parse(covers.since);
    expect([id, Math.abs(first - Math.max(Date.parse(first_recorded_at!), nowMs() - 90 * 24 * 60 * 60_000)) < 60_000, items.every((g) => Date.parse(g.since) >= first - 60_000)]).toEqual([id, true, true]);
  }
  demo.manages.set(false);
  expect(told().filter((p) => p.id === "activity" || p.reason || p.first_recorded_at || (p.id === "positions" && p.since))).toEqual([]);
  expect(interruptionList("files").payload).toBeNull();
  vi.mocked(interruptionList).mockImplementation((id: string) => past.of(id) as never);
});

test("where Nora does not answer the page says that, and not that there is nothing", async () => {
  const open = async () => { const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }); await act(async () => root.render(<QueryClientProvider client={client}><StatusPage /></QueryClientProvider>)); return client; };
  vi.mocked(healthList).mockImplementationOnce(() => { throw new TypeError("no way to Nora"); });
  const client = await open();
  await vi.waitFor(() => onceDone(() => expect(head()[0]).toBe("Nora doesn't answer.")));
  expect(box.querySelectorAll("[data-part], .nothing").length).toBe(0);
  // Over what was known before, only that it could not be read again.
  await act(async () => void client.refetchQueries());
  await vi.waitFor(() => onceDone(() => expect(head()[0]).toBe("WhatsApp needs you.")));
  vi.mocked(healthList).mockReturnValueOnce({ outcome: "unavailable", when: "w", payload: null } as never);
  await act(async () => void client.refetchQueries({ queryKey: q.health.queryKey }));
  await vi.waitFor(() => onceDone(() => expect(box.querySelector(".note.bad")?.textContent).toContain("What you see was read at")));
  expect(head()[0]).toBe("WhatsApp needs you.");
});

test("that Nora does not answer is said only when she was asked properly", async () => {
  for (const [error, first] of [[new Refused(), undefined], [new SignedOut(), undefined], [new Unavailable("w"), undefined]] as const) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(healthList).mockImplementationOnce(() => { throw error; });
    await client.prefetchQuery({ ...q.health, queryFn: () => Promise.reject(error) });
    client.setQueryDefaults(q.health.queryKey, { enabled: false });
    await act(async () => root.unmount());
    root = createRoot(box);
    await act(async () => root.render(<QueryClientProvider client={client}><StatusPage /></QueryClientProvider>));
    expect([head()[0], box.querySelectorAll(".note.bad").length]).toEqual([first, 1]);
  }
});

test("what it says first leads to the row it speaks of and opens it, and where all is well it leads nowhere", async () => {
  const reached: Element[] = [];
  Object.assign(HTMLElement.prototype, { scrollIntoView(this: HTMLElement) { reached.push(this); } });
  const go = () => act(async () => box.querySelector<HTMLElement>("h2 button")!.click()), row = (id: string) => box.querySelector(`[data-part="${id}"]`)!;
  past.of = (id) => (id === "files" ? read([]) : nothing);
  await show([part("platform.signal"), part("files", { state: "unavailable" }), part("social", { state: "degraded" }), part("model")]);
  await go();
  expect([reached, row("files").querySelector("details")!.open, document.activeElement]).toEqual([[row("files")], true, row("files").querySelector("summary")]);
  // One without days before has nothing to open.
  await show([part("platform.signal"), part("social", { state: "degraded" }), part("model")]);
  await go();
  expect([reached.at(-1), document.activeElement]).toEqual([row("social"), row("social").querySelector(".now-is")]);
  await show([part("platform.signal"), part("model")]);
  expect(box.querySelector("h2 button")).toBeNull();
});
