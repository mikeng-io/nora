import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { View } from "./views";

type Items = { items: { value: string; label: ReactNode }[]; value: string | null; onValueChange: (v: string) => void };
vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a> }));
// The glass controls as plain ones: what is tried here is what they are given and what they do.
vi.mock("glisse", () => ({
  SegmentedControl: ({ items, value, onValueChange, "aria-label": label }: Items & { "aria-label": string }) => <div role="radiogroup" aria-label={label}>{items.map((i) => <button key={i.value} role="radio" aria-checked={i.value === value} onClick={() => onValueChange(i.value)}>{i.label}</button>)}</div>,
  Switch: ({ checked, disabled, onCheckedChange, "aria-labelledby": by }: { checked: boolean; disabled: boolean; onCheckedChange: (on: boolean) => void; "aria-labelledby": string }) => <button role="switch" aria-labelledby={by} aria-checked={checked} disabled={disabled} onClick={() => onCheckedChange(!checked)} />,
  Modal: ({ open, onOpenChange, children }: { open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode }) => (open ? <div role="dialog">{children}<button onClick={() => onOpenChange(false)}>leave</button></div> : null),
}));

let root: Root | undefined, box: HTMLElement;
/** The page over a fresh sample, whose person proved who they are just now unless said otherwise. */
async function open(view: View = "people", { proven = true } = {}) {
  const { ManagePage } = await import("./ManagePage");
  const { session } = await import("../shell/session");
  const { sampleProposed: nora } = await import("../api/sample/proposed");
  const { onAnnounce } = await import("../api/sample/state");
  if (proven) await nora.prove();
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, may_manage: true, operator: false } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  onAnnounce(() => void client.invalidateQueries());
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><ManagePage view={view} /></QueryClientProvider>));
  await sees(() => expect(box.querySelector(".soul, .room, .vitals")).not.toBeNull());
  return { manage: vi.spyOn(nora, "manage"), nora };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const row = (name: string) => [...box.querySelectorAll(".soul")].find((r) => r.querySelector("b")?.textContent === name)!;
/** What each room's knot says of somebody, and what the line through it says. */
const knots = (name: string, what = "data-given") => [...row(name).querySelectorAll("td")].map((td) => td.getAttribute(what));
/** The choice for one place in the opened row. */
const at = (place: string) => [...box.querySelectorAll(".where > li")].find((li) => li.querySelector("b")?.textContent === place)!;
const chosen = (place: string) => at(place).querySelector("[aria-checked=true]")?.textContent;

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

const NONE = Array(6).fill("none");
const unproven = { proven: false };

test("everyone stands against every room with what was given there, and what was given for all of a place beside it", async () => {
  await open();
  expect([knots("Theo"), knots("Theo", "data-over")]).toEqual([NONE, Array(6).fill("talk")]);
  expect([knots("Ada"), knots("Ada", "data-over")]).toEqual([["none", "none", "none", "talk", "none", "none"], ["none", "none", "look", "look", "look", "none"]]);
  expect(knots("Bo", "data-over")).toEqual(Array(6).fill("shut"));
  // What stands beneath a deny is still shown, for it is still written.
  expect(knots("Bo")[1]).toBe("talk");
  expect(row("Bo").textContent).toContain("Shut out of Friends");
  expect(row("Ada").textContent).toContain("All of Crag club, topos");
  expect(knots("Anyone else")).toEqual(["none", "none", "speak", "none", "none", "none"]);
});

test("the first change asks for proof, goes on by itself once it is given, and is said not to be in force until it is", async () => {
  const { manage } = await open("people", unproven);
  await press(row("Jonas").querySelector("button"));
  await press(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(knots("Jonas")[1]).toBe("none");
  await press(button(box.querySelector("[role=dialog]")!, "Use your passkey"));
  await sees(() => expect(knots("Jonas")[1]).toBe("talk"));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  expect(at("Flat 12").textContent).toContain("Not in force yet");
  // Asked again after the proof, it is the same operation.
  expect(manage).toHaveBeenCalledTimes(2);
  expect(new Set(manage.mock.calls.map(([id]) => id)).size).toBe(1);
  await sees(() => expect(at("Flat 12").textContent).not.toContain("Not in force yet"));
});

test("without the proof nothing is changed, and nothing is said to have gone wrong", async () => {
  await open("people", unproven);
  await press(row("Jonas").querySelector("button"));
  await press(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button(box, "leave"));
  expect(box.querySelector("[role=alert]")).toBeNull();
  expect(knots("Jonas")[1]).toBe("none");
});

test("what a member list gives cannot be taken back: that is said first, and only then are they shut out", async () => {
  const { manage, nora } = await open();
  // Somebody gave it as well, and taking that back leaves what the list holds.
  await act(async () => void (await nora.manage("given", { kind: "allow", subject: "person-lin", actions: ["speak"], place: "room-flat" })));
  manage.mockClear();
  await press(row("Lin").querySelector("button"));
  await press(button(at("Flat 12"), "Not set"));
  expect(manage).not.toHaveBeenCalled();
  expect(at("Flat 12").textContent).toContain("comes from the room's member list");
  await press(button(at("Flat 12"), "Shut them out"));
  await sees(() => expect(knots("Lin")[1]).toBe("shut"));
  expect(at("Flat 12").querySelector("[role=status]")).toBeNull();
  await press(button(at("Flat 12"), "Talk"));
  await sees(() => expect(chosen("Flat 12")).toBe("Talk"));
});

test("where something else still allows what was taken back, that is said", async () => {
  await open();
  await press(row("Ada").querySelector("button"));
  await press(button(at("topos"), "Not set"));
  await sees(() => expect(at("topos").textContent).toContain("Something else still allows it"));
  await press(row("Jonas").querySelector("button"));
  await press(button(at("lifts"), "Not set"));
  await sees(() => expect(knots("Jonas")).toEqual(NONE));
  expect(at("lifts").querySelector("[role=status]")).toBeNull();
});

test("shutting somebody out of all of a place is asked first", async () => {
  await open();
  await press(row("Jonas").querySelector("button"));
  await press(button(at("All of Friends"), "Shut out"));
  expect(at("All of Friends").textContent).toContain("Nora stops answering Jonas in all of Friends");
  expect(knots("Jonas", "data-over")).toEqual(NONE);
  await press(button(at("All of Friends"), "Shut them out"));
  await sees(() => expect(knots("Jonas", "data-over")).toEqual(Array(6).fill("shut")));
  expect(at("lifts").textContent).toContain("Shut out, for all of Friends");
  expect(at("All of Friends").textContent).toContain("Shut out here");
});

test("a change that stops half way says that part of it was done", async () => {
  const { manage } = await open();
  await press(row("Tobias").querySelector("button"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete" })).mockImplementationOnce(async () => ({ outcome: "unavailable" }));
  await press(button(at("general"), "Talk"));
  await sees(() => expect(at("general").querySelector("[role=alert]")?.textContent).toContain("Only part of this was done"));
});

test("whoever may not decide it reads the same in words, with nothing to press", async () => {
  const { nora } = await open();
  const places = (await nora.resources()).payload!.map((p) => ({ ...p, actions: ["manage_members" as const] }));
  await act(async () => root!.unmount());
  vi.spyOn(nora, "resources").mockResolvedValue({ outcome: "ok", when: "w", payload: places });
  await open();
  await press(row("Jonas").querySelector("button"));
  expect(at("lifts").textContent).toContain("Talk");
  expect(box.querySelectorAll(".person1 [role=radio], .person1 .b, .person1 [role=switch]")).toHaveLength(0);
  await press(row("Theo").querySelector("button"));
  expect([...box.querySelectorAll(".person1 .kept .st")].map((s) => s.textContent)).toEqual(["Yes", "No", "No"]);
  expect(box.querySelectorAll(".person1 [role=switch]")).toHaveLength(0);
});

test("a server whose rooms cannot be listed says so, over the people and among the rooms", async () => {
  const { nora } = await open();
  expect(box.querySelector(".note.bad")).toBeNull();
  const places = (await nora.resources()).payload!.map((p) => (p.kind === "space" ? { ...p, listing: "unavailable" as const } : p));
  for (const view of ["people", "rooms"] as const) {
    await act(async () => root!.unmount());
    vi.spyOn(nora, "resources").mockResolvedValue({ outcome: "ok", when: "w", payload: places });
    await open(view);
    expect(box.textContent).toContain(view === "people" ? "Some rooms of Crag club may be missing here" : "Its rooms can't be listed right now");
  }
});

test("where another place's member list holds it, that place is named", async () => {
  const { nora } = await open();
  const { statements } = nora;
  await act(async () => root!.unmount());
  vi.spyOn(nora, "statements").mockImplementation(async (place) => {
    const read = await statements(place);
    return { ...read, payload: read.payload!.map((s) => ({ ...s, sources: [{ kind: "member_list" as const, resource: "place-crag" }] })) };
  });
  await open();
  await press(row("Jonas").querySelector("button"));
  expect(at("lifts").textContent).toContain("From the member list of Crag club");
});

test("whoever cannot prove themselves yet is not given to look after it, and that is said", async () => {
  await open();
  await press(row("Jonas").querySelector("button"));
  const given = () => [...box.querySelectorAll<HTMLButtonElement>("[aria-labelledby^=k-manage], [aria-labelledby=k-delegate]")];
  expect(given().map((s) => s.disabled)).toEqual([true, true, true]);
  expect(box.querySelector(".person1")!.textContent).toContain("Jonas needs a passkey or a second factor first");
  await press(row("Mei").querySelector("button"));
  expect(given().map((s) => s.disabled)).toEqual([false, false, false]);
});

test("anyone at all can be let in and is never shut out", async () => {
  await open();
  await press(row("Anyone else").querySelector("button"));
  expect(button(at("topos"), "Look")).toBeDefined();
  expect(button(at("topos"), "Shut out")).toBeUndefined();
  expect(box.querySelectorAll(".person1 [role=switch]")).toHaveLength(0);
  // A large server is opened in one go, for whoever is in it.
  await press(button(at("All of Crag club"), "Talk"));
  await sees(() => expect(knots("Anyone else", "data-over")).toEqual(["none", "none", "talk", "talk", "talk", "none"]));
});

test("those a statement names are there though nobody can say who else is", async () => {
  const { nora } = await open();
  await act(async () => root!.unmount());
  vi.spyOn(nora, "managedPeople").mockResolvedValue({ outcome: "unavailable", when: "2026-12-01T00:00:00Z", payload: null });
  await open();
  await sees(() => expect(box.querySelector(".note.bad")).not.toBeNull());
  expect(knots("Ravi")[0]).toBe("talk");
});

test("a room that is gone is no column, and is said to be gone among the rooms", async () => {
  await open();
  expect(box.querySelector("thead")!.textContent).not.toContain("summer-trip");
  await act(async () => root!.unmount());
  await open("rooms");
  const gone = [...box.querySelectorAll(".room")].find((r) => r.querySelector("b")?.textContent === "summer-trip")!;
  expect(gone.textContent).toContain("No longer there");
  expect(box.querySelector(".room")!.textContent).toContain("Signal, takes in everything said");
});
