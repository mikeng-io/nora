// For tests: one page of the panel beside its menu, over a fresh sample or over a Nora who answers otherwise.
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, useSyncExternalStore, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, vi } from "vitest";
import type { Place } from "../api/managed";
import type { PageName } from "./names";

const held = vi.hoisted(() => {
  const heard = new Set<() => void>();
  const resolve = (to: string, params?: Record<string, string>) => (params ? to.replace(/\$(\w+)/g, (_, key: string) => encodeURIComponent(params[key] ?? "")) : to);
  const all = { search: {} as Record<string, string | undefined>, went: [] as string[], heard, resolve, set(search: Record<string, string | undefined>) { all.search = search; heard.forEach((h) => h()); },
  // The very same each time, as the router's own is: an effect that waits for it would run without end.
  async go({ to, params, search }: { to: string; params?: Record<string, string>; search?: (was: object) => Record<string, string | undefined> }) { const resolved = resolve(to, params); if (resolved !== ".") all.went.push(resolved); all.set(typeof search === "function" ? Object.fromEntries(Object.entries(search(all.search)).filter(([, v]) => v !== undefined)) : (search ?? {})); } }; return all;
});
/** The address, as far as the panel reads and writes it. */
export const at = held;
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, to, params, search: _s, state: _st, hash: _h, activeOptions: _, viewTransition: __, ...rest }: { children: ReactNode; to: string; params?: Record<string, string>; search?: unknown; state?: unknown; hash?: string; activeOptions?: unknown; viewTransition?: unknown }) => <a href={held.resolve(to, params)} {...rest}>{children}</a>,
  Navigate: ({ to, params }: { to: string; params?: Record<string, string> }) => <i data-sent={held.resolve(to, params)} />,
  useSearch: () => useSyncExternalStore((h) => { held.heard.add(h); return () => void held.heard.delete(h); }, () => held.search),
  CatchBoundary: ({ children }: { children: ReactNode }) => children, useBlocker: () => {}, useNavigate: () => held.go, useLocation: ({ select }: { select: (at: object) => unknown }) => select({ pathname: location.pathname, state: {} }), useRouter: () => ({ preloadRoute: async () => {}, history: { location: { state: {} } } }),
}));
vi.mock("@portal/ui/dialog", () => import("../shell/inPlace"));

let root: Root | undefined;
export let box: HTMLElement;
type Asks = { item?: string; search?: Record<string, string>; until?: string; places?: (all: Place[]) => Place[]; real?: (url: URL, request: Request) => Response | null | Promise<Response | null>; oneGroup?: boolean; /** Whether it is seen on a phone. */ phone?: boolean; /** What was read on the page before. */ read?: QueryClient };
/** One page of the panel beside its menu, over a fresh sample or, with `real`, over a Nora who answers as the sample but where that says otherwise. */
export async function open(page: PageName, { item, search = {}, until = "h1, [data-sent]", places, real, oneGroup = false, phone = false, read }: Asks = {}) {
  vi.restoreAllMocks();
  at.search = search;
  at.went.length = 0;
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("fetch", async (request: Request) => (await real(new URL(request.url), request)) ?? (await import("../api/sample/fetch")).sampleFetch(request));
  }
  const [{ default: PanelPage }, { default: Menu }, { addressOf }, { ProofAsked }, { session }, { demo }, { standing }, { onAnnounce }, { newCache }, { onPhone }] = await Promise.all([
    import("./PanelPage"), import("./Menu"), import("./pages"), import("../shell/proof"), import("../shell/session"), import("../api/demo"), import("../api/sample/manage"), import("../api/sample/state"), import("../api/cache"), import("../shell/phone"),
  ]);
  demo.oneGroup.set(oneGroup);
  onPhone.set(phone);
  if (places) { const all = standing.places; vi.spyOn(standing, "places").mockImplementation(() => places(all())); }
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" } } });
  const client = read ?? newCache();
  // A page left up goes on asking, also when the test is over and its window is gone.
  if (root) await gone();
  onAnnounce(() => void client.invalidateQueries());
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><div className="rail"><Menu path={item ? `${addressOf(page)}/${item}` : addressOf(page)} phone={phone} /></div><main><PanelPage page={page} item={item} /></main><ProofAsked /></QueryClientProvider>));
  // An answer may lead to the next question, which is asked only once that answer was drawn. So all of it is there once everything was drawn and nothing more was asked or came meanwhile.
  let news = 0, before = 0;
  const done = client.getQueryCache().subscribe(() => void (news += 1));
  do {
    await sees(() => { expect(box.querySelector(`main :is(${until})`)).not.toBeNull(); expect(client.isFetching()).toBe(0); });
    // That all of it was read is not yet that it was drawn: on a busy machine what a part says of its fault comes later than that.
    await sees(() => expect(box.querySelector("main :is([data-slot=skeleton], .tacked)")).toBeNull());
    before = news;
    await act(async () => { await new Promise((told) => setTimeout(told)); });
  } while (client.isFetching() || news !== before);
  done();
  return { client };
}
/** Waits until something is there. It is not done by `act`, within which React holds back what it draws until all of it has ended: so what is there for a while alone is seen as well. */
export async function sees(is: () => void) {
  const world = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
  world.IS_REACT_ACT_ENVIRONMENT = false;
  try { await vi.waitFor(is); }
  finally { world.IS_REACT_ACT_ENVIRONMENT = true; }
}
export const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
export const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
export const menu = () => [...box.querySelectorAll(".cp-menu a")].map((a) => a.textContent);
export const main = () => box.querySelector("main")!;
/** Types into a field, as a person does. */
export const type = (field: Element | null | undefined, text: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, text);
  field!.dispatchEvent(new Event("input", { bubbles: true }));
});
export const gone = async () => { await act(async () => root!.unmount()); root = undefined; box.remove(); };
/** Chooses something from one of the lists of a page, or of a part of it. */
export async function choose(list: string, name: string, within: Element = main()) {
  await press(within.querySelector(`[role=combobox][aria-label="${list}"]`) ?? [...within.querySelectorAll("[role=combobox]")].find((c) => (c.getAttribute("aria-labelledby") ?? "").split(" ").some((id) => document.getElementById(id)?.textContent === list)));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].some((o) => o.textContent === name)).toBe(true));
  await press([...document.querySelectorAll("[role=option]")].find((o) => o.textContent === name));
}
/** Somebody who has just shown that it is them, so that nothing asks for it. */
export const proven = async () => { (await import("../api/sample/state")).sampleState.signedInAgain = true; await (await import("../api/sample/manage")).access.prove(); };
/** What can be pressed or filled in on a page, but for the ways to other pages and for what only changes how a list is shown. */
export const controls = () => [...main().querySelectorAll("button, input:not([aria-hidden=true]), select, [role=switch], [role=combobox]")].filter((c) => !c.closest(".cp-of, .cp-by, .cp-find, .cp-sorts"));

/** One card by its name. */
export const card = (name: string) => [...main().querySelectorAll("[role=region]")].find((c) => c.querySelector("h2")?.textContent === name)!;
/** One of the figures that stand side by side, by its name. */
export const figureOf = (name: string) => [...main().querySelectorAll(".cp-figures > section")].find((s) => s.querySelector("h2, h3")?.textContent === name)!;
/** What such a figure is, and what is said below it. */
export const figure = (name: string) => [figureOf(name).querySelector(".cp-figure")!.textContent, figureOf(name).querySelector(".cp-change")!.textContent];
/** What happened, row by row, and each of them in the words of its cells. */
export const rows = () => [...main().querySelectorAll(".dt tbody tr:not([data-group])")];
export const said = (row: Element | undefined) => [...(row?.children ?? [])].map((cell) => cell.textContent!.trim());
/** The sample with something else for some of its reads. */
export async function answering(what: (sample: typeof import("../api/sample/panel")) => object) { const sample = await import("../api/sample/panel"); vi.doMock("../api/sample/panel", () => ({ ...sample, ...what(sample) })); return sample; }
/** Makes the clock of the sample stand, and says at what. It runs twenty times as fast as ours: a minute of it is over in three seconds. */
export async function clockStands() {
  const clock = await import("../api/sample/clock"), at = clock.sampleNow();
  vi.doMock("../api/sample/clock", () => ({ ...clock, sampleNow: () => at }));
  onTestFinished(() => void vi.doUnmock("../api/sample/clock"));
  vi.resetModules();
  return at;
}
/** The connections, steps and parts of the sample, made into others. */
export async function standing(states: Record<string, string>, { steps = "done", parts = {} }: { steps?: "done" | "unread"; parts?: Record<string, string | [state: string, reason: string]> } = {}) {
  const told = (id: string | null) => { const [state = "ok", reason = null] = [id === null ? [] : (parts[id] ?? [])].flat(); return { state, reason }; };
  const sample = await import("../api/sample/panel"), { connections } = sample, all = connections(), vital = await import("../api/sample/health"), { healthList } = vital, read = healthList();
  vi.doMock("../api/sample/panel", () => ({ ...sample, connections: () => ({ ...all, items: all.items.map((c) => ({ ...c, state: states[c.id] ?? "connected", reason: told(c.health_part).reason })) }), steps: () => { if (steps === "unread") throw new Error("no line"); return { items: [{ id: "model", state: "done" }, { id: "group", state: "done" }], complete: true }; } }));
  vi.doMock("../api/sample/health", () => ({ ...vital, healthList: () => ({ ...read, payload: { ...read.payload, items: read.payload!.items.map((x) => ({ ...x, ...told(x.id), since: null })) } }) }));
  vi.resetModules();
}

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } unobserve() {} disconnect() {} });
  // The sample takes its time as Nora would; here it takes a fifth of it.
  const real = setTimeout, over = setInterval;
  vi.stubGlobal("setTimeout", (does: () => void, ms = 0) => real(does, ms / 5));
  vi.stubGlobal("setInterval", (does: () => void, ms = 0) => over(does, ms / 5));
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(async () => {
  vi.doUnmock("../api/sample/panel");
  vi.doUnmock("../api/sample/health");
  if (root) await gone();
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});
