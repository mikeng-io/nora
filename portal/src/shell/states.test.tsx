import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { SignedOut, Unavailable, Unserved } from "../api/client";
import { demo } from "../api/demo";
import { people, rooms } from "../api/sample/common";
import { Panel } from "../circle/Panel";
import DocumentPage from "../documents/DocumentPage";
import DocumentsPage from "../documents/DocumentsPage";
import { ManagePage } from "../manage/ManagePage";
import MusicPage from "../music/MusicPage";
import { NoraPage } from "../nora/NoraPage";
import { PersonPage } from "../people/PersonPage";
import { RoomPage } from "../rooms/RoomPage";
import { ReadNotice } from "../threads/ReadNotice";
import { ThreadPage } from "../threads/ThreadPage";
import { ThreadsPage } from "../threads/ThreadsPage";
import { YouPage } from "../you/YouPage";
import { askAgain, present } from "./session";
import { Waiting } from "./states";

let box: HTMLElement, root: Root;
async function show(what: () => ReactNode) {
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: what });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const count = (what: string) => box.querySelectorAll(what).length;
const again = () => box.querySelector<HTMLButtonElement>(".note.bad button");

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  askAgain();
  present({ person: people.you, operator: true });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.answers.set("now"); });
  document.body.replaceChildren();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

const PAGES: [string, () => ReactNode][] = [
  ["threads", () => <ThreadsPage />], ["thread", () => <ThreadPage id="thread-dinner" />], ["the map's words", () => <Panel />],
  ["person", () => <PersonPage id={people.ravi.id} />], ["room", () => <RoomPage id={rooms.hikers.id} />], ["music", () => <MusicPage />],
  ["documents", () => <DocumentsPage tab="documents" />], ["files", () => <DocumentsPage tab="files" />], ["document", () => <DocumentPage id="doc-hill" />],
  ["you", () => <YouPage />], ["manage", () => <ManagePage view="people" />], ["status", () => <ManagePage view="status" />], ["nora", () => <NoraPage />],
];
test.each(PAGES)("%s: what is still to come, what is nothing and what cannot be read each look like it", async (_, page) => {
  demo.answers.set("late");
  await show(page);
  expect([count(".tacked") > 0, count(".nothing"), count(".note.bad")]).toEqual([true, 0, 0]);
  await act(async () => root.unmount());
  demo.answers.set("nothing");
  await show(page);
  await vi.waitFor(() => act(async () => expect([count(".tacked"), count(".nothing") > 0, count(".note.bad")]).toEqual([0, true, 0])));
  await act(async () => root.unmount());
  demo.answers.set("unread");
  await show(page);
  await vi.waitFor(() => act(async () => expect([count(".tacked"), count(".nothing"), !!again()]).toEqual([0, 0, true])));
  // It is asked again, and then it is there.
  demo.answers.set("now");
  await act(async () => again()!.click());
  await vi.waitFor(() => act(async () => expect([count(".tacked"), count(".note.bad")]).toEqual([0, 0])));
});

test("one press asks again for everything on the page that failed, and nothing is offered where that would not help", async () => {
  demo.answers.set("unread");
  await show(() => <YouPage />);
  await vi.waitFor(() => act(async () => expect(count(".note.bad")).toBeGreaterThan(3)));
  demo.answers.set("late");
  await act(async () => again()!.click());
  await vi.waitFor(() => act(async () => expect([count(".tacked") > 3, count(".note.bad")]).toEqual([true, 0])));
  for (const [error, offered] of [[new Unavailable(), true], [new Unserved(), false], [new SignedOut(), false]] as const) {
    await act(async () => root.unmount());
    await show(() => <ReadNotice error={error} what="This" />);
    expect([count(".note.bad"), !!again()]).toEqual([1, offered]);
  }
});

test("what was there before stays with its note, and is not asked for twice at a time", async () => {
  const answer = vi.fn().mockRejectedValueOnce(new Unavailable("w")).mockReturnValue(new Promise(() => {}));
  await show(function Kept() { return <ReadNotice error={useQuery({ queryKey: ["kept"], queryFn: answer, initialData: 1, staleTime: 0 }).error} what="This" />; });
  await vi.waitFor(() => act(async () => expect(again()?.disabled).toBe(false)));
  await act(async () => again()!.click());
  await vi.waitFor(() => act(async () => expect(again()!.disabled).toBe(true)));
  await act(async () => again()!.click());
  expect([count(".note.bad"), answer.mock.calls.length]).toEqual([1, 2]);
});

test("what takes the place of a shape goes on in its beat, and one that comes later begins its own", async () => {
  vi.useFakeTimers({ toFake: ["performance"] });
  const since = () => box.querySelector<HTMLElement>(".tacked")!.style.getPropertyValue("--since");
  let shape: ReactNode = <Waiting key="a" what="This" />;
  const Shape = () => shape;
  const put = (next: ReactNode) => act(async () => { shape = next; root.render(<Shape />); });
  await act(async () => { (root = createRoot(box)).render(<Shape />); });
  expect(since()).toBe("0ms");
  vi.advanceTimersByTime(700);
  await put(<Waiting key="b" what="That" />);
  expect(since()).toBe("-700ms");
  await put(null);
  vi.advanceTimersByTime(700);
  await put(<Waiting key="c" what="More" />);
  expect(since()).toBe("0ms");
  vi.useRealTimers();
});
