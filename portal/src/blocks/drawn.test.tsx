import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { mediaOf } from "../api/sample/pictures";
import { onPaper } from "../shell/dark";
import { theme } from "../shell/theme";
import type { Node } from "./blocks";
import { Drawn } from "./registry";
import { Photo, Reading } from "./shared";

const area = vi.hoisted(() => ({ read: (): Promise<[number, number, number, number]> => Promise.resolve([0, 0, 10, 10]) }));
vi.mock("../map/extent", () => ({ extent: () => area.read() }));
const drawing = vi.hoisted(() => ({ wait: Promise.resolve() }));
vi.mock("../map/still", () => ({ still: async ({ dark, spots }: { dark: boolean; spots: unknown[] }) => { await drawing.wait; return { url: dark ? "dark.webp" : "light.webp", spots: spots.map(() => [5, 5]) }; } }));
vi.mock("mermaid", () => ({ default: { initialize: () => {}, render: async () => { await drawing.wait; return { svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40"><text>drawn</text></svg>' }; } } }));

let box: HTMLElement, root: Root;
const open = async (type: string, props: object) => { await act(async () => (root = createRoot(box)).render(<Drawn of={{ type, props } as Node} />)); await act(async () => { await new Promise((r) => setTimeout(r)); }); };
const at = (name: string, lat?: number, lng = lat) => ({ name, ...(lat !== undefined && { lat, lng }) });
const map = (...places: object[]) => open("Map", { caption: "c", places });
const plan = (...places: object[]) => open("Plan", { stops: places.map((place, i) => ({ title: `Stop ${i}`, place })) });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); onPaper.set(false); theme.set("auto"); });
  Object.assign(area, { read: () => Promise.resolve([0, 0, 10, 10]) });
  drawing.wait = Promise.resolve();
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const REACH = "The map does not reach here.", NONE = "The map can't be drawn right now.";
test("a place is said to be beyond the map only where it is known how far the map reaches", async () => {
  const said = async (how: typeof map, ...places: object[]) => { await how(...places); const text = box.textContent!; await act(async () => root.unmount()); return [REACH, NONE, "The places without a letter are not on this map.", "Not every stop is on this map."].filter((s) => text.includes(s)); };
  const [here, far, nowhere] = [at("Here", 5), at("Far", 50), at("Somewhere")];
  expect([await said(map, here), await said(map, far), await said(map, here, far), await said(map, nowhere)]).toEqual([[], [REACH], ["The places without a letter are not on this map."], []]);
  expect([await said(plan, here), await said(plan, far), await said(plan, here, far), await said(plan, nowhere)]).toEqual([[], [REACH], ["Not every stop is on this map."], []]);
  area.read = () => Promise.reject(new Error("no answer"));
  expect([await said(map, here), await said(plan, here), await said(map, nowhere)]).toEqual([[NONE], [NONE], []]);
  area.read = () => new Promise(() => {});
  expect([await said(map, far), await said(plan, far)]).toEqual([[], []]);
  // Until then it is still to come, which paper has to wait for and says when it did not.
  for (const how of [map, plan]) {
    await how(here);
    expect(box.querySelector(".late[data-drawing]")?.textContent).toBe("The map was not ready when this was printed.");
    await act(async () => root.unmount());
  }
});

test.each([
  ["diagram", () => open("Diagram", { source: "flowchart LR\n  A-->B", caption: "c" }), () => box.querySelector(".bk-drawn")!.shadowRoot?.textContent, () => box.querySelector(".bk-drawn")!.hasAttribute("data-dark")],
  ["map", () => map(at("Here", 5)), () => box.querySelector("img")?.getAttribute("src"), () => box.querySelector("img")!.hasAttribute("data-dark")],
])("a %s drawn for the dark is on paper until one drawn for paper is there", async (_, show, seen, dark) => {
  await act(async () => theme.set("dark"));
  await show();
  expect([!!seen(), dark()]).toEqual([true, true]);
  let done = () => {};
  drawing.wait = new Promise((r) => { done = r; });
  await act(async () => onPaper.set(true));
  expect([!!seen(), dark()]).toEqual([true, true]);
  await act(async () => { done(); await new Promise((r) => setTimeout(r)); });
  expect([!!seen(), dark(), box.querySelector("[data-drawing]")]).toEqual([true, false, null]);
});

test("what is not drawn when it is put on paper is there in its words, and leaves them once it is drawn", async () => {
  let done = () => {};
  drawing.wait = new Promise((r) => { done = r; });
  await act(async () => (root = createRoot(box)).render(<Drawn of={{ type: "Section", props: {}, children: [{ type: "Diagram", props: { source: "flowchart LR\n  A-->Harbour", caption: "c" } }, { type: "Map", props: { caption: "c", places: [at("Here", 5)] } }] } as Node} />));
  await act(async () => { await new Promise((r) => setTimeout(r)); });
  expect(box.textContent).not.toContain("Harbour");
  await act(async () => onPaper.set(true));
  const late = () => [...box.querySelectorAll(".late")].map((el) => el.textContent);
  // It is only late. That it cannot be drawn would not be true.
  expect(late()).toEqual(["This diagram was not ready when this was printed. This is what it says.flowchart LR\n  A-->Harbour", "The map was not ready when this was printed."]);
  expect([box.textContent!.includes("can't be drawn"), box.querySelector<HTMLElement>(".bk-drawn")!.hidden]).toEqual([false, true]);
  await act(async () => { done(); await new Promise((r) => setTimeout(r)); });
  expect([box.textContent!.includes("Harbour"), late(), box.querySelector<HTMLElement>(".bk-drawn")!.hidden]).toEqual([false, [], false]);
});

test("what cannot be drawn says so on the screen and on paper", async () => {
  drawing.wait = Promise.reject(new Error("no picture"));
  drawing.wait.catch(() => {});
  await act(async () => (root = createRoot(box)).render(<Drawn of={{ type: "Section", props: {}, children: [{ type: "Diagram", props: { source: "flowchart LR\n  A-->Harbour", caption: "c" } }, { type: "Map", props: { caption: "c", places: [at("Here", 5)] } }] } as Node} />));
  await act(async () => { await new Promise((r) => setTimeout(r)); });
  const said = () => [box.textContent!.includes("This diagram can't be drawn."), box.textContent!.includes(NONE), box.querySelector(".late")];
  expect(said()).toEqual([true, true, null]);
  await act(async () => onPaper.set(true));
  await act(async () => { await new Promise((r) => setTimeout(r)); });
  expect(said()).toEqual([true, true, null]);
});

test("a part of a document that nobody comes near is drawn once the page is calm, and one on a card waits for its reader", async () => {
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  const part = { type: "Diagram", props: { source: "flowchart LR\n  A-->B", caption: "c" } } as Node;
  await act(async () => (root = createRoot(box)).render(<>{["doc-1", null].map((id) => <Reading key={id} value={{ id, blobs: [] }}><Drawn of={part} /></Reading>)}</>));
  const drawn = () => [...box.querySelectorAll(".bk-near")].map((n) => !!n.querySelector(".bk-drawn"));
  expect(drawn()).toEqual([false, false]);
  await act(async () => { await new Promise((r) => setTimeout(r, 1_500)); });
  expect(drawn()).toEqual([true, false]);
});

test("numbers of any size draw a line, and one that was added up is said as it was meant", async () => {
  const wrong = vi.spyOn(console, "error").mockImplementation(() => {});
  for (const values of [[1e15 - 1, 1e15], [1e15, 1e15], [-1e15, 1e15], [0.1 + 0.2, 0.7], [0, 1e-9], [1e15 - 0.125, 1e15]]) {
    await open("Chart", { kind: "line", caption: "c", data: values.map((value, i) => ({ label: `p${i}`, value })) });
    expect(box.innerHTML, String(values)).not.toMatch(/NaN|Infinity|00000000004/);
    expect(box.querySelectorAll(".ys span").length, String(values)).toBeGreaterThan(1);
    await act(async () => root.unmount());
  }
  expect(wrong).not.toHaveBeenCalled();
  await open("Figure", { label: "Saved", value: 0.1 + 0.2, target: 1234567.25 });
  expect(box.textContent).toContain("0.3 of 1,234,567.25");
});

test("a plan of seats says who is coming, for one table as for several", async () => {
  const rows = ["yes", "yes", "maybe", "no"].map((answer, i) => ({ title: `P${i}`, answer }));
  await open("List", { title: "Dinner", seats: 8, groups: [{ title: "Table 1", rows }] });
  expect(box.querySelector(".bk-top")!.textContent).toBe("Dinner2 coming, 1 not sure yet, 1 not coming");
});

test("a picture that did not arrive is not said to be gone, and is asked for again when there is a network", async () => {
  const media = mediaOf("peak"), blobs = [{ hash: media, key: "peak" }];
  await act(async () => (root = createRoot(box)).render(<Reading value={{ id: null, blobs }}><Photo of={{ media, alt: "Hills" }} /><Photo of={{ media: "none", alt: "Lost" }} /></Reading>));
  await act(async () => void box.querySelector("img")!.dispatchEvent(new Event("error")));
  expect([...box.querySelectorAll(".bk-gone small")].map((e) => e.textContent)).toEqual(["This picture can't be shown.", "This picture is not there any more."]);
  await act(async () => void dispatchEvent(new Event("online")));
  expect([box.querySelectorAll("img").length, box.querySelectorAll(".bk-gone").length]).toEqual([1, 1]);
});
