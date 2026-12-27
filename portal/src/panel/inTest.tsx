// For tests: one page of the panel beside its menu, over a fresh sample or over a Nora who answers otherwise.
import { QueryClientProvider } from "@tanstack/react-query";
import { act, useSyncExternalStore, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, vi } from "vitest";
import type { Place } from "../api/managed";
import type { PageName } from "./names";

const held = vi.hoisted(() => { const heard = new Set<() => void>(); const all = { search: {} as Record<string, string | undefined>, went: [] as string[], heard, set(search: Record<string, string | undefined>) { all.search = search; heard.forEach((h) => h()); } }; return all; });
/** The address, as far as the panel reads and writes it. */
export const at = held;
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, to, search: _s, activeOptions: _, viewTransition: __, ...rest }: { children: ReactNode; to: string; search?: unknown; activeOptions?: unknown; viewTransition?: unknown }) => <a href={to} {...rest}>{children}</a>, Navigate: ({ to }: { to: string }) => <i data-sent={to} />,
  useSearch: () => useSyncExternalStore((h) => { held.heard.add(h); return () => void held.heard.delete(h); }, () => held.search),
  useNavigate: () => async ({ to, search }: { to: string; search?: (was: object) => Record<string, string | undefined> }) => { if (to !== ".") held.went.push(to); held.set(typeof search === "function" ? Object.fromEntries(Object.entries(search(held.search)).filter(([, v]) => v !== undefined)) : (search ?? {})); },
}));
vi.mock("@portal/ui/dialog", () => import("../shell/inPlace"));

let root: Root | undefined;
export let box: HTMLElement;
type Asks = { item?: string; search?: Record<string, string>; until?: string; places?: (all: Place[]) => Place[]; real?: (url: URL) => Response | null; oneGroup?: boolean };
/** One page of the panel beside its menu, over a fresh sample or, with `real`, over a Nora who answers as the sample but where that says otherwise. */
export async function open(page: PageName, { item, search = {}, until = "h1, [data-sent]", places, real, oneGroup = false }: Asks = {}) {
  vi.restoreAllMocks();
  at.search = search;
  at.went.length = 0;
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("fetch", async (request: Request) => real(new URL(request.url)) ?? (await import("../api/sample/fetch")).sampleFetch(request));
  }
  const [{ default: PanelPage }, { default: Menu }, { addressOf }, { ProofAsked }, { session }, { demo }, { standing }, { onAnnounce }, { newCache }] = await Promise.all([
    import("./PanelPage"), import("./Menu"), import("./pages"), import("../shell/proof"), import("../shell/session"), import("../api/demo"), import("../api/sample/manage"), import("../api/sample/state"), import("../api/cache"),
  ]);
  demo.oneGroup.set(oneGroup);
  if (places) { const all = standing.places; vi.spyOn(standing, "places").mockImplementation(() => places(all())); }
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = newCache();
  onAnnounce(() => void client.invalidateQueries());
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><div className="rail"><Menu path={addressOf(page)} phone={false} /></div><main><PanelPage page={page} item={item} /></main><ProofAsked /></QueryClientProvider>));
  await sees(() => { expect(box.querySelector(`main :is(${until})`)).not.toBeNull(); expect(client.isFetching()).toBe(0); });
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  return { client };
}
export const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
export const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
export const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
export const menu = () => [...box.querySelectorAll(".cp-menu a")].map((a) => a.textContent);
export const main = () => box.querySelector("main")!;
/** Types into a field, as a person does. */
export const type = (field: Element | null | undefined, text: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, text);
  field!.dispatchEvent(new Event("input", { bubbles: true }));
});
export const gone = async () => { await act(async () => root!.unmount()); box.remove(); };
/** Chooses something from one of the lists of a page, or of a part of it. */
export async function choose(list: string, name: string, within: Element = main()) {
  await press(within.querySelector(`[role=combobox][aria-label="${list}"]`) ?? [...within.querySelectorAll("[role=combobox]")].find((c) => (c.getAttribute("aria-labelledby") ?? "").split(" ").some((id) => document.getElementById(id)?.textContent === list)));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].some((o) => o.textContent === name)).toBe(true));
  await press([...document.querySelectorAll("[role=option]")].find((o) => o.textContent === name));
}
/** Somebody who has just shown that it is them, so that nothing asks for it. */
export const proven = async () => { (await import("../api/sample/state")).sampleState.signedInAgain = true; await (await import("../api/sample/manage")).access.prove(); };
/** What can be pressed or filled in on a page, but for the ways to other pages. */
export const controls = () => [...main().querySelectorAll("button, input:not([aria-hidden=true]), select, [role=switch], [role=combobox]")];

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } unobserve() {} disconnect() {} });
  // The sample takes its time as Nora would; here it takes a fifth of it.
  const real = setTimeout;
  vi.stubGlobal("setTimeout", (does: () => void, ms = 0) => real(does, ms / 5));
  localStorage.clear();
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});
