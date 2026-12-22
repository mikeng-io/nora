import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { GraphRow } from "../api/proposed";
import { talk } from "../conversation/state";
import { session } from "../shell/session";
import { setMoving } from "../thread/pace";
import GraphPage, { type GraphSearch } from "./GraphPage";
import { ann, ben, given, hours, matter, row, surface } from "./testing";

let go: (to: GraphSearch) => void;
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => ({ search }: { search: GraphSearch }) => go(search), Link: ({ children }: { children: ReactNode }) => <a>{children}</a> }));
vi.mock("../now", () => ({ nowMs: () => Date.parse("2026-05-10T12:00:00Z"), now: () => new Date("2026-05-10T12:00:00Z"), pace: () => 1 }));

let root: Root | undefined, box: HTMLElement;
async function open(rows: GraphRow[], search: GraphSearch = {}, complete = true) {
  const client = new QueryClient();
  client.setQueryData(["graph"], { outcome: "ok", when: hours(0), payload: { items: rows, order: "newest", complete, next_cursor: null } });
  function Page() {
    const [at, setAt] = useState(search);
    go = setAt;
    return <GraphPage search={at} came="/" />;
  }
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><Page /></QueryClientProvider>));
  await pass(4_000);
}
const pass = (ms: number) => act(async () => void vi.advanceTimersByTime(ms));
const press = async (key: string) => { await act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }))); await pass(3_000); };
const click = async (el: Element) => { await act(async () => { (el as HTMLElement).focus(); (el as HTMLElement).click(); }); await pass(600); };
const find = <T extends Element = HTMLElement>(what: string) => box.querySelector<T>(what)!;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  vi.stubGlobal("ResizeObserver", class { constructor(private readonly call: () => void) {} observe() { this.call(); } disconnect() {} unobserve() {} });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(surface);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("convo") ? new DOMRect(1050, 0, 390, 900) : new DOMRect(0, 0, 1440, 900);
  });
  vi.stubGlobal("getComputedStyle", (el: HTMLElement) => ({ color: "rgb(1, 2, 3)", position: el.style.position, visibility: el.style.visibility }));
  session.set({ ...session.get(), me: { person: ben, may_manage: false, operator: false } });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root?.unmount(); setMoving(true); talk.open.set(true); });
  root = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

test.each([["no time at all", -0.0001], ["a day", 0.9], ["an hour", 1 / 24], ["three days", 2.9], ["a week", 7]])("whoever has been here for %s can watch it being woven, and it comes to an end", async (_, days) => {
  await open([row("hello", "item", "message", days * 24, { by: ben }), row("hi", "item", "message", Math.min(0.5, days * 24), { by: ann })]);
  const weave = find(".gtime button"), was = weave.getAttribute("aria-label");
  await click(weave);
  expect(weave.getAttribute("aria-label")).not.toBe(was);
  expect(Number(find<HTMLInputElement>(".gtime input").value)).toBeLessThan(0);
  await pass(16_000);
  expect(weave.getAttribute("aria-label")).toBe(was);
  expect(find<HTMLInputElement>(".gtime input").value).toBe("0");
  expect(find(".gtime > div path").getAttribute("d")).not.toContain("NaN");
});

test("a matter is told to its end though nothing says when its next step is due, and the keyboard stays with it", async () => {
  await open(matter().map((r) => ({ ...r, due_at: null })), { tell: "aim" });
  const says = find(".gsay");
  expect(says.textContent).toContain("words of asked");
  for (const word of ["agreed", "belief", "aim", "step"]) {
    await press("ArrowRight");
    expect(says.textContent).toContain(`words of ${word}`);
  }
  await click(find(".greel > button:nth-last-of-type(2)"));
  expect(find(".gacts")).toBeTruthy();
  expect(find(".gsay")).toBe(says);
  expect(find(".gtell").contains(document.activeElement)).toBe(true);
  await click(find(".gacts button:nth-of-type(2)"));
  expect(says.textContent).toContain("words of asked");
  expect(find(".gtell").contains(document.activeElement)).toBe(true);
  await press("Escape");
  expect(find(".gtell")).toBeNull();
});

test("somebody has no time, so a telling asked of them opens what is held about them instead", async () => {
  await open([...matter(), row("ann", "entity", "person", null, { text: "Ann" })], { tell: "ann" });
  expect(find(".gtell")).toBeNull();
  expect(find(".gread h2").textContent).toBe("Ann");
});

test("a belief is worded as it stands: held, held at the time, or questioned and then never as sure", async () => {
  const told = async (more: Partial<GraphRow>) => {
    await open(matter().map((r) => (r.id === "belief" ? { ...r, ...more } : r)), { row: "belief" });
    const words = find(".gself").textContent!;
    await act(async () => root!.unmount());
    return words;
  };
  expect(await told({})).toMatch(/Nora believes.*She is sure of it/);
  expect(await told({ state: "settled", ended_at: hours(-1) })).toMatch(/Nora believed.*She was sure of it/);
  const questioned = await told({ state: "disputed" });
  expect(questioned).toContain("questioned");
  expect(questioned).not.toMatch(/sure of it/);
});

test("the keyboard walks only what is there at the moment shown", async () => {
  await open(matter());
  const range = find<HTMLInputElement>(".gtime input");
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(range, "-0.25"); range.dispatchEvent(new Event("input", { bubbles: true })); });
  await pass(100);
  find(".gstage").focus();
  const heard = () => find("p.sr").textContent;
  await press("ArrowRight");
  expect(heard()).toContain("words of belief");
  for (const key of ["ArrowUp", "ArrowRight", "ArrowRight"]) await press(key);
  expect(heard()).toContain("words of belief");
  await press("ArrowDown");
  expect(heard()).toContain("words of talk");
});

test("when a row or the list is closed the keyboard is back where it was", async () => {
  await open(matter());
  const flag = find(".gflag");
  await click(flag);
  expect(find(".gread")).toBeTruthy();
  await press("Escape");
  expect(document.activeElement).toBe(flag);
  await click(find(".glistb"));
  const line = find(".glist .li");
  await click(line);
  await press("Escape");
  expect(document.activeElement).toBe(line);
  await click(find(".glisth button"));
  expect(document.activeElement).toBe(find(".glistb"));
});

test("where nothing moves by itself there is nothing to watch, and nothing pretends to run", async () => {
  setMoving(false);
  await open(matter());
  expect(find(".gtime button")).toBeNull();
  expect(find(".gtime input")).toBeTruthy();
});

test("the picture makes room when the conversation opens and closes beside it", async () => {
  const convo = Object.assign(document.createElement("div"), { className: "convo" });
  convo.style.position = "sticky";
  document.body.append(convo);
  await open(matter());
  const beside = given.get("frame")![0]!;
  convo.style.visibility = "hidden";
  await act(async () => talk.open.set(false));
  await pass(1_000);
  expect(given.get("frame")![0]).toBeGreaterThan(beside + 100);
});

test("that nothing came of a row is not said, and that part of the graph is missing is", async () => {
  await open([row("alone", "item", "message", 5, { by: ann })], { row: "alone" }, false);
  expect(find(".gmid .gside").textContent).toBe("");
  expect(find(".gnote").textContent).toContain("could not be read");
});
