import { QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { api } from "../api/client";
import { readNewest } from "../api/newest";
import { ownStorage, unsent } from "../conversation/unsent";
import { present } from "../shell/session";
import { call, ended, shownBy, type Call } from "./calling";
import { CallEnded, CallKey } from "./CallKey";
import CallPage, { seenBy } from "./CallPage";
import type { Offer } from "./messages";
import { onceDone } from "../testWait";

vi.mock("@portal/ui/dialog", () => import("../shell/inPlace"));
vi.mock("./Her", () => ({ Her: () => null }));
vi.mock("../api/newest", () => ({ readNewest: vi.fn(async () => {}) }));

const OFFER: Offer = { id: "call", provider: "Example", knows_faces: true, quiet_seconds: 30, longest_seconds: 600 };
const OPEN: Call = {
  offer: OFFER, step: "open", refused: null, mood: "awake", seeking: false, mic: true, micRefused: null, voice: true, camera: null, coming: false, cameraRefused: null, outputs: [], output: "default",
  said: [{ id: "a", by: "person", text: "Who is coming?", state: "settled" }, { id: "b", by: "nora", text: "Three so far, and", state: "cut_off" }], view: null, faces: null, me: null, who: null, asked: {}, quiet: null,
};
let root: Root, box: HTMLElement;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("AudioWorkletNode", class {});
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: async () => { throw Object.assign(new Error(), { name: "NotFoundError" }); } } });
  // Nothing is read before it is known who is here.
  present({ person: { id: "person-you", name: "Ines" } });
  unsent.set({ ...unsent.get(), who: "person-you" });
  for (const kept of ["call-own", "call-words", "call-nerd"]) ownStorage.removeItem(kept);
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});
afterEach(async () => { await act(async () => { root.unmount(); call.set(null); ended.set(null); }); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const show = (now: Call | null) => act(async () => { call.set(now); root.render(<CallPage back={{ current: null }} />); });
const key = (name: string) => [...box.querySelectorAll<HTMLButtonElement>("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const press = (name: string) => act(async () => key(name)!.click());
const pressed = (name: string) => key(name)!.getAttribute("aria-pressed");
const camera = (): NonNullable<Call["camera"]> => ({ view: document.createElement("video"), back: false, turns: true });

test("before a first call it names who hears it, and says what to do where the microphone was refused", async () => {
  await show({ ...OPEN, step: "telling", said: [] });
  expect(box.textContent).toContain("Your voice goes there");
  expect(box.textContent).toContain("Example");
  expect(box.querySelector("[role=alert]")).toBeNull();
  await show({ ...OPEN, step: "telling", said: [], refused: "denied" });
  expect(box.querySelector("[role=alert]")!.textContent).toContain("Allow it in the browser's settings");
  expect(key("Try again")).toBeDefined();
});

test("every switch has a name and shows how it stands", async () => {
  await show(OPEN);
  expect(["Microphone", "Nora's voice", "Camera", "Words on screen"].map(pressed)).toEqual(["true", "true", "false", "true"]);
  await press("Microphone");
  await press("Nora's voice");
  expect(["Microphone", "Nora's voice"].map(pressed)).toEqual(["false", "false"]);
  expect(box.querySelector(".callmood")!.textContent).toBe("Your microphone is off");
});

test("the words can be hidden, but not while her voice is off, for then they are all that comes of her", async () => {
  await show(OPEN);
  expect(box.querySelector(".callwords")!.textContent).toContain("Three so far, and …");
  await press("Words on screen");
  expect([box.querySelector(".callwords"), ownStorage.getItem("call-words")]).toEqual([null, "no"]);
  await press("Nora's voice");
  expect(box.querySelector(".callwords")).not.toBeNull();
  expect(box.querySelector("[aria-live=polite]")!.textContent).toBe("Three so far, and");
});

test("how their own picture shows is remembered, and hidden or not it says that she sees it", async () => {
  const its = camera();
  await show({ ...OPEN, camera: its, view: { type: "in_view", status: "ok", names: ["Mei"], others: 1, may_be_you: false } });
  expect(pressed("Small")).toBe("true");
  for (const [name, own] of [["Beside her", "beside"], ["Hidden", "hidden"]] as const) {
    await press(name);
    expect([box.querySelector<HTMLElement>(".callyours")!.dataset.own, ownStorage.getItem("call-own"), box.querySelector(".callsends")!.textContent]).toEqual([own, own, "Nora sees this"]);
    // The same picture all the while: taken out of the page it would stop, and with it what is sent.
    expect(box.querySelector("video")).toBe(its.view);
  }
  expect(box.querySelector(".callseen")!.textContent).toBe("Mei, someone she doesn't know");
  expect(key("Back camera")).toBeDefined();
});

test("nobody there, somebody unknown and not knowing are told apart", () => {
  const seen = (status: "ok" | "unavailable", names: string[] = [], others = 0) => seenBy({ type: "in_view", status, names, others, may_be_you: false });
  expect([seen("ok"), seen("ok", [], 2), seen("unavailable")]).toEqual(["Nobody in view", "2 people she doesn't know", "Nora can't tell who is there"]);
});

test("where her voice can come out is offered only where there is a choice", async () => {
  await show(OPEN);
  expect(key("Where her voice plays")).toBeUndefined();
  await show({ ...OPEN, outputs: [{ id: "default", name: "Loudspeaker" }, { id: "x", name: "Headset" }] });
  expect(key("Where her voice plays")).toBeDefined();
});

test("that it ends soon is said with a way to stay, and that she sees to something stands until it is answered", async () => {
  // The clock stands still: on a slow machine more than the half second would go by before it is drawn.
  const at = performance.now();
  vi.spyOn(performance, "now").mockReturnValue(at);
  await show({ ...OPEN, quiet: at + 9_500, asked: { x: "waiting" } });
  expect(box.querySelector(".callquiet")!.textContent).toContain("The call ends in 10 seconds");
  expect(box.querySelector(".callnotes")!.textContent).toContain("Nora is seeing to it");
  await press("Stay");
  expect(box.querySelector(".callquiet")).toBeNull();
  await show({ ...OPEN, asked: { x: "failed" } });
  expect(box.querySelector(".callnotes")!.textContent).toBe("That did not work. Ask again in writing.");
});

const beside = async (items: Offer[] | null) => {
  vi.spyOn(api, "GET").mockResolvedValue({ data: { outcome: items ? "ok" : "unavailable", when: "", payload: items && { items } }, response: new Response() } as never);
  await act(async () => root.render(<QueryClientProvider client={newCache()}><CallEnded /><CallKey /></QueryClientProvider>));
  await act(async () => { await new Promise((go) => setTimeout(go, 20)); });
};

test("they can say that a face is theirs only while that can be, and hear when it was not found", async () => {
  const seen = (may_be_you: boolean, me: Call["me"] = null) => show({ ...OPEN, camera: camera(), me, view: { type: "in_view", status: "ok", names: [], others: 1, may_be_you } });
  await seen(false);
  expect(key("That's me")).toBeUndefined();
  await seen(true);
  expect(key("That's me")!.getAttribute("aria-disabled")).not.toBe("true");
  await seen(true, "looking");
  expect(key("That's me")!.getAttribute("aria-disabled")).toBe("true");
  await seen(true, "missed");
  expect(box.querySelector(".callnotes")!.textContent).toContain("Nora didn't find your face");
});

test("the way to call is there only for whoever she offers one", async () => {
  await beside([]);
  expect(key("Call Nora")).toBeUndefined();
  await act(async () => root.unmount());
  root = createRoot(box);
  await beside(null);
  expect(key("Call Nora")).toBeUndefined();
  await act(async () => root.unmount());
  root = createRoot(box);
  await beside([OFFER]);
  await vi.waitFor(() => onceDone(() => expect(key("Call Nora")).toBeDefined()));
});

test("back in the conversation it says why the call ended, and its lines are read again", async () => {
  await beside([OFFER]);
  await act(async () => call.set(OPEN));
  expect(readNewest).not.toHaveBeenCalled();
  await act(async () => { call.set(null); ended.set("too_long"); });
  expect(readNewest).toHaveBeenCalledTimes(1);
  expect(box.querySelector("[role=alert]")!.textContent).toBe("The call ended because it had reached the longest a call can be.");
  await press("Close this notice");
  expect(box.querySelector("[role=alert]")).toBeNull();
});

type Face = NonNullable<Call["faces"]>["faces"][number];
const FACE: Face = { number: 1, name: "Ada", by_caller: false, box: [0.1, 0.2, 0.2, 0.3], joined: "likeness", pictures: 4, steady: 0.91, likeness: 0.71, score: 0.94, turn: 0.1, sharpness: 210, size: 120 };
const faces = (...some: Partial<Face>[]): NonNullable<Call["faces"]> => ({ type: "faces", took_seconds: 0.041, faces: some.map((f) => ({ ...FACE, ...f })) });

test("the marks that she is given are on the caller's own picture, turned round with it where that is a mirror", async () => {
  await show({ ...OPEN, camera: camera(), faces: faces({}, { number: 2, name: null, likeness: null, box: [0.6, 0.2, 0.2, 0.3] }) });
  const marks = () => [...box.querySelectorAll<HTMLElement>(".facemark")];
  expect(marks().map((m) => m.textContent)).toEqual(["1 Ada", "?"]);
  expect(parseFloat(marks()[0]!.style.left)).toBeCloseTo(70);
  await show({ ...OPEN, camera: { ...camera(), back: true }, faces: faces({}) });
  expect(parseFloat(marks()[0]!.style.left)).toBeCloseTo(10);
  await press("Hidden");
  expect(marks()).toEqual([]);
});

test("the nerd view shows what was measured on the large picture, and is remembered", async () => {
  const camera_ = camera();
  await show({ ...OPEN, camera: camera_, faces: faces({}) });
  expect(box.querySelector(".facereadings")).toBeNull();
  await press("Nerd view");
  expect([pressed("Nerd view"), pressed("Beside her"), ownStorage.getItem("call-nerd")]).toEqual(["true", "true", "yes"]);
  await show({ ...OPEN, camera: camera_, faces: faces({ name: null, likeness: null, joined: "place" }) });
  const mark = box.querySelector(".facemark")!.textContent!, readings = box.querySelector(".facereadings")!.textContent!;
  expect(mark).toContain("by place");
  expect(mark).toContain("LIKENESS–");
  expect(readings).toContain("41 ms");
  expect(readings).toContain("face 1 is Ada");
  expect(readings).toContain("face 1 must be known anew");
});

test("where faces are not known there is no nerd view", async () => {
  await show({ ...OPEN, offer: { ...OFFER, knows_faces: false }, camera: camera() });
  expect(key("Nerd view")).toBeUndefined();
});

const who = (state: NonNullable<Call["who"]>["state"], name = ""): Call["who"] => ({ number: 2, name, state });
const typed = (name: string) => act(async () => {
  const field = box.querySelector<HTMLInputElement>("#call-who")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, name);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});

test("a press on a face she does not know asks who it is, and one she knows by herself has none", async () => {
  await show({ ...OPEN, camera: camera(), faces: faces({}, { number: 2, name: null, likeness: null, box: [0.6, 0.2, 0.2, 0.3] }, { number: 3, name: "Paul", by_caller: true }) });
  expect(key("Say who face 1 is")).toBeUndefined();
  expect(key("Say anew who Paul is")).toBeDefined();
  expect(box.querySelector(".callyours")!.textContent).toContain("Press a face to say who it is.");
  await press("Say who face 2 is");
  expect(box.querySelector("label")!.textContent).toBe("Who is this?");
  expect(box.querySelector(".callwho")!.textContent).toContain("For this call only");
  expect(key("Name them")!.getAttribute("aria-disabled")).toBe("true");
  await typed("Paul; (2)");
  expect(box.querySelector<HTMLInputElement>("#call-who")!.value).toBe("Paul 2");
  expect(key("Name them")!.getAttribute("aria-disabled")).not.toBe("true");
  await press("Not now");
  expect(box.querySelector(".callwho")).toBeNull();
});

test("faces are pressed only where their picture shows", async () => {
  await show({ ...OPEN, camera: camera(), faces: faces({ name: null, likeness: null }) });
  await press("Hidden");
  expect(key("Say who face 1 is")).toBeUndefined();
});

test("how a name went is said, and why it was not taken", async () => {
  const said = async (now: Call["who"]) => { await show({ ...OPEN, camera: camera(), who: now }); return box.querySelector(".callnotes")!.textContent; };
  expect(await said(who("looking", "Paul"))).toBe("Nora looks at that face.");
  expect(await said(who("member", "Theo"))).toContain("A member here is called Theo");
  expect(await said(who("missed", "Paul"))).toContain("Nora couldn't give Paul to that face");
});

test("a name is settled by the picture that has it, and by nobody else's", () => {
  const now: Call = { ...OPEN, camera: camera(), who: who("looking", "Paul") };
  expect(shownBy(now, faces({ name: "Paul" }))).not.toHaveProperty("who");
  expect(shownBy(now, faces({ name: "Paul", by_caller: true }))).toMatchObject({ who: null });
  expect(shownBy(now, { type: "name_refused", reason: "member" })).toMatchObject({ who: { name: "Paul", state: "member" } });
  expect(shownBy({ ...now, who: null }, { type: "name_refused", reason: "member" })).toEqual({});
});
