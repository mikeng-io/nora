import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Holding } from "../../api/holdings";
import { store } from "../../shell/store";
import { setMoving } from "../../thread/pace";
import type { Held } from "../holdings";
import { graphOf, hours, line, matter, row } from "../testing";
import { Replay } from "./Replay";

/** Whether the device can draw it, or refuses a part of it. */
let draws: boolean | "refuses";
const drawn = { hold: vi.fn(), fit: vi.fn(), draw: vi.fn(), close: vi.fn() };
vi.mock("./yarn", async (original) => ({ ...(await original<object>()), yarnOn: () => { if (draws === "refuses") throw new Error("refused"); return draws ? drawn : null; } }));
vi.mock("./sewn", () => ({ letters: async () => {}, sew: (text: string) => ({ wide: 5, rows: [text.length / 4], picture: null }) }));

let root: Root, box: HTMLElement, wide: number;
const close = vi.fn(), open = vi.fn();
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const press = async (key: string) => { await act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }))); await pass(100); };
const heard = () => box.querySelector("[aria-live]")!.textContent;
const labels = (of: string) => [...box.querySelectorAll(of)].map((e) => e.textContent);
const wove = async (rows: Holding[]) => ({ ...(await graphOf(rows)), present: 0 });
/** The rows of the page, which may change while it plays, and how much of them cannot be read. */
async function play(rows: Holding[], change: (g: Awaited<ReturnType<typeof wove>>) => void = () => {}) {
  const first = await wove(rows), trouble = store(0);
  change(first);
  const graph = store(first), held = { graph, came: store(0), trouble, follow: async () => {}, say: () => {} } as unknown as Held;
  await act(async () => root.render(<Replay held={held} open={open} close={close} />));
  await pass(300);
  return { trouble, becomes: async (next: typeof first) => { await act(async () => graph.set(next)); await pass(300); } };
}

beforeEach(() => {
  draws = true;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  vi.stubGlobal("ResizeObserver", class { constructor(private readonly call: (all: unknown[]) => void) {} observe() { this.call([{ contentRect: { width: 1440, height: 810 } }]); } disconnect() {} });
  // Nothing has a size here by itself.
  vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(() => wide);
  vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(810);
  wide = 1440;
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
});
afterEach(async () => {
  await act(async () => { root.unmount(); setMoving(true); });
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.clearAllMocks();
});

test("it plays what people said, what she took from it and what she means to do, and is stepped with the keyboard", async () => {
  await play(matter());
  expect(labels(".gsaid")).toEqual(["“words of asked”", "“words of agreed”"]);
  // It is named where it comes down, and again in the morning.
  expect(new Set(labels(".ghangs b"))).toEqual(new Set(["words of step"]));
  expect(heard()).toMatch(/Nora believes.*words of belief/);
  await press("ArrowRight");
  expect(heard()).toMatch(/Nora means to.*words of step/);
  await press("ArrowRight");
  expect(heard()).toBe("");
  await press("ArrowLeft");
  expect(heard()).toContain("words of step");
  await press("Escape");
  expect(close).toHaveBeenCalledOnce();
});
test("what hangs over the days to come leads to its matter", async () => {
  await play(matter());
  await act(async () => box.querySelector<HTMLElement>(".ghangs")!.click());
  expect(open.mock.calls[0]![0].row.id).toBe("aim");
});
test("where nothing moves it waits to be stepped, and shows each step as it ends", async () => {
  setMoving(false);
  await play(matter());
  const at = () => drawn.draw.mock.lastCall![0];
  expect([at().night, at().sewn[0].front]).toEqual([1, "words of belief".length / 4]);
  await pass(4_000);
  expect(heard()).toContain("words of belief");
  await press("ArrowRight");
  expect(heard()).toContain("words of step");
  await press("ArrowRight");
  expect(at().night).toBe(0);
});
test.each([["there is no news", true, [row("said", "item", "message", 5, { by: "ann" }), row("old", "claim", "fact", 300, { state: "current", lines: line("cites", "said") })]], ["it cannot be drawn", false, matter()]])("where %s it leads back", async (_, can, rows) => {
  draws = can;
  await play(rows);
  expect(close).toHaveBeenCalled();
});
test("what gave way to another is struck through beside what holds now, and a picture is shown where nobody wrote a word", async () => {
  const before = { title: null, summary: "On Friday, all six of us.", text: "On Friday, all six of us.", due_at: null, written_at: hours(-20) }, picture = { id: "p", kind: "picture" as const, small: null, width: 4, height: 3, seconds: null };
  await play(matter().filter((r) => r.id !== "agreed").map((r) => (
    r.id === "belief" ? { ...r, form: "situation", title: "Dinner with the cousins", summary: "On Wednesday, all eight of us.", before: { ...before, title: "Dinner with the cousins" } }
      : r.id === "asked" ? { ...r, form: "media", text: "A long table", attached: [{ kind: "image" as const, description: "A long table", picture }] }
        : r.id === "step" ? { ...r, before: { ...before, summary: null, due_at: hours(50) } } : r)));
  expect(labels(".gtold s")).toEqual(["On Friday, all six of us."]);
  expect(labels(".gtold span")).toEqual(["On Wednesday, all eight of us."]);
  expect(labels(".gsaid .bare")).toEqual(["A long table"]);
  expect(labels(".ghangs s")).toHaveLength(1);
  expect(labels(".ghangs span")).toHaveLength(2);
});
test("what is over says so, and leads to its matter", async () => {
  await play(matter().flatMap((r) => (r.id === "step" ? [] : r.id === "aim" ? { ...r, state: "ended" as const, ending: "achieved" as const, ended_at: hours(-1) } : r)));
  expect(new Set(labels(".ghangs[data-over] span"))).toEqual(new Set([expect.stringMatching(/^Done/)]));
});
test("somebody who can no longer be named is still heard", async () => {
  await play(matter().map((r) => (r.id === "asked" ? { ...r, by: "unnamed", people: [] } : r)));
  expect(labels(".gsaid")).toEqual(["“words of asked”", "“words of agreed”"]);
  expect(box.querySelectorAll(".gsaid .av")).toHaveLength(2);
});
test("the surface is given back when it closes, and it closes when the browser takes the surface away", async () => {
  await play(matter());
  expect(close).not.toHaveBeenCalled();
  await act(async () => void box.querySelector("canvas")!.dispatchEvent(new Event("webglcontextlost")));
  expect(close).toHaveBeenCalledOnce();
  expect(drawn.close).not.toHaveBeenCalled();
  await act(async () => root.render(null));
  expect(drawn.close).toHaveBeenCalledOnce();
});
test("a device that refuses a part of it is told of, and it leads back", async () => {
  const told = vi.fn();
  vi.stubGlobal("reportError", told);
  draws = "refuses";
  await play(matter());
  expect([told.mock.calls.length, close.mock.calls.length]).toEqual([1, 1]);
});
test("what comes while it plays does not stop it, and what is taken away is told no longer", async () => {
  const { becomes } = await play(matter()), films = () => drawn.hold.mock.calls.length, more = [row("late", "item", "message", 2, { by: "ann" }), row("later", "claim", "situation", 1, { state: "current", lines: line("cites", "late") })];
  expect(films()).toBe(1);
  const next = await wove([...matter(), ...more]);
  next.of("later")!.read = false;
  await becomes(next);
  expect([films(), labels(".gsaid")]).toEqual([1, ["“words of asked”", "“words of agreed”"]]);
  // Once a row that it tells is gone it is told anew, without it.
  await becomes(await wove(matter().filter((r) => r.id !== "asked").map((r) => (r.id === "talk" ? { ...r, lines: line("cites", "agreed") } : r))));
  expect([films(), labels(".gsaid")]).toEqual([2, ["“words of agreed”"]]);
});
test("what it said before is struck through no longer once it may not be told", async () => {
  const before = { title: "Dinner with the cousins", summary: "On Friday, all six of us.", text: "On Friday, all six of us.", due_at: null, written_at: hours(-20) };
  const rows = (was: typeof before | null) => matter().map((r) => (r.id === "belief" ? { ...r, form: "situation", title: before.title, summary: "On Wednesday, all eight of us.", before: was } : r));
  const { becomes } = await play(rows(before));
  expect(labels(".gtold s")).toEqual([before.summary]);
  await becomes(await wove(rows(null)));
  expect([labels(".gtold s"), labels(".gtold span")]).toEqual([[], ["On Wednesday, all eight of us."]]);
});
test("words that cannot be read are told of", async () => {
  const { trouble } = await play(matter(), (g) => { g.of("belief")!.read = false; });
  expect([box.querySelector(".gwait"), drawn.hold.mock.calls.length]).toEqual([null, 0]);
  await act(async () => trouble.set(1));
  expect(box.querySelector(".gwait[role=status]")!.textContent).toMatch(/can't be read/);
});
test("a page that is turned stays at its step where nothing moves", async () => {
  setMoving(false);
  let sized = (_: unknown[]) => {};
  vi.stubGlobal("ResizeObserver", class { constructor(call: (all: unknown[]) => void) { sized = call; } observe() { sized([{ contentRect: { width: 1440, height: 810 } }]); } disconnect() {} });
  await play(matter());
  await press("ArrowRight");
  expect(heard()).toContain("words of step");
  await act(async () => sized([{ contentRect: { width: 390, height: 844 } }]));
  await pass(300);
  expect([drawn.hold.mock.calls.length, heard()]).toEqual([2, expect.stringContaining("words of step")]);
});
test("while the page has no size nothing is drawn, and then it goes on", async () => {
  await play(matter());
  const many = () => drawn.draw.mock.calls.length, before = many();
  wide = 0;
  await pass(300);
  const folded = many();
  wide = 1440;
  await pass(300);
  expect([before > 0, folded, many() > folded]).toEqual([true, before, true]);
});
