import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { api } from "../api/client";
import { ok, people } from "../api/sample/common";
import { mediaItem, sampleAttached } from "../api/sample/photos";
import { sampleThreads } from "../api/sample/threads";
import { Card } from "../graph/Card";
import { weaver } from "../graph/weave";
import { hours, NOW, row } from "../graph/testing";
import { askAgain, present } from "../shell/session";
import { Evidence, type Seen } from "./Evidence";
import { Shots, shotsOf, useLarge } from "./sent";
import { ThreadsPage } from "./ThreadsPage";

let box: HTMLElement, root: Root;
async function show(what: () => ReactNode) {
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: what });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
/** What is read comes a moment later, and React draws it only when that moment is inside `act`. */
const sees = (what: () => void) => vi.waitFor(async () => { await act(async () => { await new Promise((then) => setTimeout(then, 20)); }); what(); }, { timeout: 5_000 });
const press = (key: string) => act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })));
const dialog = () => document.querySelector("[data-slot=dialog-content]");
const said = () => dialog()?.querySelector("[role=status]")?.textContent;

const words = (id: string, text: string | null, attached: Seen["sent"]): Seen => ({ id, as: "said", by: people.mei, text, sent: attached, at: "2026-12-20T09:00:00Z" });
const three = ["photo-0-0", "photo-7-2", "photo-13-1"].map((id) => sampleAttached(id));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  for (const seen of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(seen, class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", (media: string) => ({ media, matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** Nothing is laid out here, and the carousel turns only what has a width: each slide is given one, side by side. */
function laid() {
  const wide = (of: Element) => (of.matches("[data-slot=carousel-item], [data-slot=carousel-content], [data-slot=carousel-content] > div") ? 500 : 0);
  const at = (of: Element) => (of.matches("[data-slot=carousel-item]") ? [...of.parentElement!.children].indexOf(of) * 500 : 0);
  for (const [name, is] of [["offsetWidth", wide], ["offsetHeight", wide], ["offsetLeft", at], ["offsetTop", () => 0]] as const) vi.spyOn(HTMLElement.prototype, name, "get").mockImplementation(function (this: HTMLElement) { return is(this); });
}

test("a picture stands beside the words of its message, and nothing that Nora sees in it stands as what somebody said", async () => {
  await show(() => <Evidence seen={[words("a", "come make something", three.slice(0, 1)), words("b", null, three.slice(1, 2))]} />);
  const [with_, without] = [...box.querySelectorAll(".piece")];
  expect(with_!.querySelector(".bub")!.textContent).toBe("come make something");
  expect(with_!.querySelector<HTMLImageElement>(".came-pic img")!.alt).toBe(three[0]!.description);
  expect(without!.querySelector(".bub")).toBeNull();
  expect(without!.querySelector<HTMLImageElement>(".came-pic img")!.alt).toBe(three[1]!.description);
});

test("without a picture of its own a thing is told as before, and one without a small copy or whose copy fails is a tile", async () => {
  await show(() => <Evidence seen={[words("a", null, [{ kind: "image", description: null, picture: null }]), words("b", "here", [sampleAttached("photo-5-0", false)]), words("c", "and", three.slice(0, 1))]} />);
  const [none, bare, broken] = [...box.querySelectorAll(".piece")];
  expect([none!.querySelector(".bub")!.textContent, none!.querySelector(".came-pic")]).toEqual(["A picture", null]);
  expect(bare!.querySelector(".came-pic .bare")!.textContent).toContain("football pitch");
  await act(async () => void broken!.querySelector("img")!.dispatchEvent(new Event("error")));
  expect([broken!.querySelector("img"), broken!.querySelector(".bare") !== null]).toEqual([null, true]);
});

test("a row of the list has one small picture at its end, which is decoration and no control of its own", async () => {
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.querySelectorAll(".threads .row-pic")).not.toHaveLength(0));
  for (const row of box.querySelectorAll(".threads .row")) expect(row.querySelectorAll(".row-pic").length).toBeLessThan(2);
  const pic = box.querySelector(".threads .row-pic")!;
  expect([pic.getAttribute("aria-hidden"), pic.querySelector("button, a"), pic.querySelector("img")?.alt ?? ""]).toEqual(["true", null, ""]);
  expect(pic.closest("a")!.classList.contains("open")).toBe(true);
  // The newest of what the thread rests on.
  expect(sampleThreads().find((th) => th.id === "thread-print")!.picture!.id).toBe("photo-3-0");
});

test("a picture opens large, the arrows turn to the next, and closing gives the keyboard back to what was pressed", async () => {
  laid();
  await show(() => <Evidence seen={[words("a", "three", three)]} />);
  const pressed = box.querySelector<HTMLButtonElement>(".came-pic")!;
  expect(dialog()).toBeNull();
  await act(async () => { pressed.focus(); pressed.click(); });
  await act(async () => void (await vi.dynamicImportSettled()));
  await sees(() => expect(said()).toBe(three[0]!.description));
  expect(document.activeElement!.getAttribute("aria-label")).toBe("Close the picture");
  await sees(() => expect(dialog()!.textContent).toContain("Mei"));
  await press("ArrowRight");
  await sees(() => expect(said()).toBe(three[1]!.description));
  await press("Escape");
  await sees(() => expect(dialog()).toBeNull());
  await sees(() => expect(document.activeElement).toBe(pressed));
});

test("a video that cannot be played is a still with its length and the reason, and one that can starts by nobody", async () => {
  const film = sampleAttached("photo-6-0");
  const get = api.GET.bind(api) as (...asked: unknown[]) => unknown;
  let full: object | null = null;
  vi.spyOn(api, "GET").mockImplementation(((path: string, asked: unknown) => (path === "/v1/files/media/{id}"
    ? Promise.resolve({ data: ok({ ...mediaItem("photo-6-0").payload, full, withheld: full ? null : "may_tell_where" }), response: new Response() })
    : get(path, asked))) as never);
  await show(() => <Evidence seen={[words("a", "look", [film])]} />);
  const open = () => act(async () => box.querySelector<HTMLButtonElement>(".came-pic")!.click());
  await open();
  await sees(() => expect(dialog()!.textContent).toContain("may say where it was taken"));
  expect([dialog()!.querySelector("video"), dialog()!.querySelector(".viewer-stage .film")!.textContent]).toEqual([null, "0:04"]);
  await act(async () => dialog()!.querySelector<HTMLButtonElement>("[data-slot=dialog-close]")!.click());
  await sees(() => expect(dialog()).toBeNull());

  full = { key: "photo-6-0/whole", hash: "b".repeat(64), media_type: "video/mp4", size: 1, width: 640, height: 800 };
  await act(async () => root.unmount());
  await show(() => <Evidence seen={[words("a", "look", [film])]} />);
  await open();
  await sees(() => expect(dialog()!.querySelector("video")).not.toBeNull());
  const video = dialog()!.querySelector("video")!;
  expect([video.autoplay, video.controls, video.getAttribute("preload"), video.hasAttribute("playsinline")]).toEqual([false, true, "metadata", true]);
  await press("Escape");
  await sees(() => expect(document.querySelector("video")).toBeNull());
});

test("the card of a row has its picture, and a row keeps it when its shape is read again", async () => {
  const attached = [sampleAttached("photo-3-0")];
  const { enter } = weaver(NOW, "ben");
  const worded = row("a", "item", "message", 1, { by: "ann", text: "look", attached });
  const knot = enter({ row: worded, unit: "u", part: false }, true)!;
  enter({ row: { ...worded, text: null, words: "not_sent", attached: [], at: hours(-1) }, unit: "u", part: false });
  expect(knot.row.attached).toEqual(attached);
  const scene = { see: () => [100, 100], size: [1000, 800], room: { left: 0, right: 0, top: 0, bottom: 0 } };
  await show(() => <Card knot={knot} came={0} aside scene={scene as never} onScene={() => {}} />);
  expect(box.querySelectorAll(".ghover .ghpic img")).toHaveLength(1);
});

test("what is looked at stays while more comes in behind it, and the arrows work from the words below", async () => {
  laid();
  let more: Seen[] = [], again = () => {};
  function Live() { const [, set] = useState(0); again = () => set((n) => n + 1); return <Evidence seen={[...more, words("a", "three", three)]} />; }
  await show(() => <Live />);
  await act(async () => box.querySelectorAll<HTMLButtonElement>(".came-pic")[1]!.click());
  await sees(() => expect(said()).toBe(three[1]!.description));
  // The same person writes again, with a picture, and it stands before the others.
  more = [{ ...words("b", "one more", [sampleAttached("photo-3-0")]), at: "2026-12-20T09:05:00Z" }];
  const pressed = box.querySelectorAll(".came-pic")[1];
  await act(async () => again());
  expect(pressed!.isConnected).toBe(true);
  expect(box.querySelectorAll(".came-pic")).toHaveLength(4);
  expect(said()).toBe(three[1]!.description);
  dialog()!.querySelector<HTMLElement>(".viewer-says")!.tabIndex = -1;
  dialog()!.querySelector<HTMLElement>(".viewer-says")!.focus();
  await press("ArrowRight");
  await sees(() => expect(said()).toBe(three[2]!.description));
});

test("what is looked at goes when the page turns to something else", async () => {
  let turn = (_: string) => {};
  function One() {
    const [of, set] = useState("a"), [large, shown] = useLarge(of);
    turn = set;
    return <><Shots shots={shotsOf(of, three, { by: people.mei, at: null })} open={(key, from) => large(shotsOf(of, three, { by: people.mei, at: null }), key, from)} />{shown}</>;
  }
  await show(() => <One />);
  await act(async () => box.querySelector<HTMLButtonElement>(".came-pic")!.click());
  await sees(() => expect(dialog()).not.toBeNull());
  await act(async () => turn("b"));
  await sees(() => expect(dialog()).toBeNull());
});

/** The sample has no original to give, so a test that looks at one is given it. */
function whole(id: string, media_type: string) {
  const get = api.GET.bind(api) as (...asked: unknown[]) => unknown, full = { key: `${id}/whole`, hash: "b".repeat(64), media_type, size: 1, width: 640, height: 800 };
  vi.spyOn(api, "GET").mockImplementation(((path: string, asked: unknown) => (path === "/v1/files/media/{id}" ? Promise.resolve({ data: ok({ ...mediaItem(id).payload, full, withheld: null }), response: new Response() }) : get(path, asked))) as never);
}

test("the arrows are a video's own while the hand is on it", async () => {
  laid();
  const film = sampleAttached("photo-6-0");
  whole("photo-6-0", "video/mp4");
  await show(() => <Evidence seen={[words("a", "look", [film, three[0]!])]} />);
  await act(async () => box.querySelector<HTMLButtonElement>(".came-pic")!.click());
  await sees(() => expect(dialog()!.querySelector("video")).not.toBeNull());
  dialog()!.querySelector("video")!.tabIndex = 0;
  dialog()!.querySelector("video")!.focus();
  await press("ArrowRight");
  expect(said()).toBe(film.description);
});

test("a whole picture that does not come leaves its small copy and says so", async () => {
  whole("photo-0-0", "image/jpeg");
  await show(() => <Evidence seen={[words("a", "look", three.slice(0, 1))]} />);
  await act(async () => box.querySelector<HTMLButtonElement>(".came-pic")!.click());
  await sees(() => expect(dialog()!.querySelectorAll(".viewer-stage img")).toHaveLength(2));
  await act(async () => void dialog()!.querySelectorAll(".viewer-stage img")[1]!.dispatchEvent(new Event("error")));
  expect([dialog()!.querySelectorAll(".viewer-stage img").length, dialog()!.textContent!.includes("could not be loaded")]).toEqual([1, true]);
});

// The last one: whatever is loaded after it is a module anew, that no stand-in of this file reaches.
test("where the large view cannot be loaded that is said beside the picture, and the page stays", async () => {
  vi.resetModules();
  vi.doMock("./Large", () => { throw new Error("away"); });
  vi.spyOn(console, "error").mockImplementation(() => {});
  const { Evidence: Fresh } = await import("./Evidence");
  await show(() => <Fresh seen={[words("a", "look", three.slice(0, 1))]} />);
  await act(async () => box.querySelector<HTMLButtonElement>(".came-pic")!.click());
  await vi.waitFor(async () => { await act(async () => {}); expect(box.querySelector("[role=alert]")).not.toBeNull(); }, 5_000);
  expect([box.querySelector(".bub")!.textContent, box.querySelectorAll(".came-pic").length]).toEqual(["look", 1]);
  vi.doUnmock("./Large");
});
