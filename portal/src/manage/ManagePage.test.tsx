import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { View } from "./views";

type Items = { items: { value: string; label: string }[]; value: string | null; onValueChange: (v: string) => void };
vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a> }));
// The glass controls as plain ones: what is tried here is what they are given and what they do.
vi.mock("glisse", () => ({
  SegmentedControl: ({ items, value, onValueChange, "aria-label": label }: Items & { "aria-label": string }) => <div role="radiogroup" aria-label={label}>{items.map((i) => <button key={i.value} role="radio" aria-checked={i.value === value} onClick={() => onValueChange(i.value)}>{i.label}</button>)}</div>,
  Switch: ({ checked, disabled, onCheckedChange, "aria-labelledby": by }: { checked: boolean; disabled: boolean; onCheckedChange: (on: boolean) => void; "aria-labelledby": string }) => <button role="switch" aria-labelledby={by} aria-checked={checked} disabled={disabled} onClick={() => onCheckedChange(!checked)} />,
  Modal: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? <div role="dialog">{children}</div> : null),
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
  await sees(() => expect(box.querySelector(".reach, .rooms, .vitals")).not.toBeNull());
  return { manage: vi.spyOn(nora, "manage"), nora };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
const button = (within: Element, name: string) => [...within.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const row = (name: string) => [...box.querySelectorAll(".soul")].find((r) => r.querySelector("b")?.textContent === name)!;
const levels = (name: string) => [...row(name).querySelectorAll("td")].map((td) => td.getAttribute("data-level"));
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

test("everyone stands against every room with what Nora says they may do there", async () => {
  await open();
  expect(levels("Theo")).toEqual(Array(6).fill("talk"));
  expect(levels("Ada")).toEqual(["none", "none", "talk", "talk", "look", "none"]);
  expect(levels("Bo")).toEqual(Array(6).fill("shut"));
  expect(row("Bo").textContent).toContain("Shut out");
  expect(levels("Anyone else")).toEqual(["none", "none", "speak", "none", "none", "none"]);
});

test("the first change asks for proof, and goes on by itself once it is given", async () => {
  const { manage } = await open("people", { proven: false });
  await press(row("Jonas").querySelector("button"));
  await press(button(at("Flat 12"), "Talk"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(levels("Jonas")[1]).toBe("none");
  await press(button(box.querySelector("[role=dialog]")!, "Use your passkey"));
  await sees(() => expect(levels("Jonas")[1]).toBe("talk"));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  // Asked again after the proof, it is the same operation.
  expect(new Set(manage.mock.calls.map(([id]) => id)).size).toBe(1);
  expect(at("Flat 12").textContent).toContain("You allowed it");
});

test("where a room's list still allows it, that is said first, and only then are they shut out there", async () => {
  const { manage } = await open();
  await press(row("Lin").querySelector("button"));
  await press(button(at("Flat 12"), "Nothing"));
  expect(manage).not.toHaveBeenCalled();
  expect(at("Flat 12").textContent).toContain("Taking it back is not enough. It comes with being in Flat 12.");
  await press(button(at("Flat 12"), "Shut them out here"));
  await sees(() => expect(levels("Lin")[1]).toBe("shut"));
  await press(button(at("Flat 12"), "Let back in"));
  await sees(() => expect(chosen("Flat 12")).toBe("Talk"));
});

test("shutting somebody out of all of it is asked first, and it can be undone", async () => {
  await open();
  await press(row("Jonas").querySelector("button"));
  await press(button(box, "Shut Jonas out of Friends"));
  expect(levels("Jonas")).toContain("talk");
  await press(button(box, "Shut them out"));
  await sees(() => expect(levels("Jonas")).toEqual(Array(6).fill("shut")));
  await press(button(box, "Let back into Friends"));
  await sees(() => expect(levels("Jonas")).not.toContain("shut"));
});

test("somebody new is registered as a person of their own, and then allowed what was chosen", async () => {
  const { manage } = await open();
  await press(button([...box.querySelectorAll(".newcomer")].find((n) => n.textContent!.includes("pocketjam"))!, "Let in"));
  await press(button(box, "Let pocketjam in"));
  await sees(() => expect(levels("pocketjam")).toEqual(["none", "none", "speak", "none", "talk", "none"]));
  expect(manage.mock.calls.map(([, op]) => op.kind)).toEqual(["register", "allow"]);
  expect(box.querySelector(".newcomers")!.textContent).not.toContain("pocketjam");
});

test("a change that stops half way says that part of it was done", async () => {
  const { manage } = await open();
  await press(button(box.querySelector(".newcomer")!, "Let in"));
  manage.mockImplementationOnce(async () => ({ outcome: "complete", subject: "person-new" })).mockImplementationOnce(async () => ({ outcome: "unavailable" }));
  await press(button(box, "Let pocketjam in"));
  await sees(() => expect(box.querySelector(".newcomer [role=alert]")?.textContent).toContain("Only part of this was done"));
});

test("whoever may not decide it reads the same in words, with nothing to press", async () => {
  const { nora } = await open();
  await act(async () => root!.unmount());
  const places = (await nora.places()).payload!.map((p) => ({ ...p, yours: ["manage_members" as const] }));
  vi.spyOn(nora, "places").mockResolvedValue({ outcome: "ok", when: "w", payload: places });
  await open();
  await press(row("Jonas").querySelector("button"));
  expect(at("lifts").textContent).toContain("Talks with Nora");
  expect(box.querySelectorAll(".person1 [role=radio], .person1 .b, .person1 [role=switch]")).toHaveLength(0);
  // Adding people is theirs, deciding what they may do is not.
  await press(button(box.querySelector(".newcomer")!, "Let in"));
  expect(box.querySelectorAll(".newcomer [role=radio]")).toHaveLength(0);
});

test("a room says how it came and what of it can be changed here", async () => {
  await open("rooms");
  const room = (name: string) => [...box.querySelectorAll(".room")].find((r) => r.querySelector("b")?.textContent === name)!;
  await press(room("Sunday hikers").querySelector("button"));
  expect(room("Sunday hikers").textContent).toContain("set in the file");
  expect(button(room("Sunday hikers"), "Take Nora out")).toBeUndefined();
  expect(room("Kyoto in March").textContent).toContain("The app does not say who is in it");
  await press(room("Kyoto in March").querySelector("button"));
  await press(button(room("Kyoto in March"), "Take Nora out"));
  await press(button(room("Kyoto in March"), "Take her out"));
  await sees(() => expect(room("Kyoto in March")).toBeUndefined());
});

test("what lies outside their reach is said without a name", async () => {
  const { nora } = await open();
  await act(async () => root!.unmount());
  const access = (await nora.access()).payload!, place = "room-flat", given = { kind: "given" as const, by: null, at: "2026-12-01T00:00:00Z" };
  const jonas = access.members.find((m) => m.person.name === "Jonas")!;
  jonas.verdicts = [
    { place, action: "view", allowed: true, because: [{ effect: "allow", place, to: "person", source: { kind: "list", room: null } }] },
    { place: "room-kyoto", action: "speak", allowed: false, because: [{ effect: "deny", place: null, to: "person", source: given }] },
  ];
  vi.spyOn(nora, "access").mockResolvedValue({ outcome: "ok", when: "w", payload: access });
  await open();
  await press(row("Jonas").querySelector("button"));
  expect(at("Flat 12").textContent).toContain("It comes with a member list");
  expect(at("Kyoto in March").textContent).toContain("They were shut out of more than this place");
  expect(button(at("Kyoto in March"), "Let back in")).toBeUndefined();
});
