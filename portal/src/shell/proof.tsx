import { useEffect, type ComponentType } from "react";
import type { Act, Done, ProofWay } from "../api/proposed";
import { undone } from "../gate/returned";
import { store } from "./store";

/** Each way that Nora names for this person. `signIn`: signing in once more does as well, though she may name no way, as where she sends no codes. `atHost`: they have none yet, and may not set up the first one here. */
export type Wanted = { ways: ProofWay[]; signIn?: boolean; atHost: boolean };
/** Who waits for proof, told whether it came, and how Nora wants it. */
export const asking = store<(Wanted & { answer: (given: boolean) => void }) | null>(null);

export const wanted = ({ steps, step, atHost }: Act): Wanted => ({ ways: steps ?? [step === "sign_in" ? "code" : "passkey"], signIn: step === "sign_in", atHost: !!atHost });

/** Goes up whenever the page of one person is gone. What was on its way for them is not asked of the next. */
let turn = 0;

/** Asks for proof and says whether it was given, or null where the window for it cannot be had. */
export async function askProof(want: Wanted): Promise<boolean | null> {
  const whose = turn;
  if (!(await loaded())) return null;
  if (whose !== turn) return false;
  let mine: (given: boolean) => void;
  const given = await new Promise<boolean>((answer) => {
    asking.get()?.answer(false);
    asking.set({ ...want, answer: (mine = answer) });
  });
  // Another question may stand there by now, whose window this must not close.
  if (asking.get()?.answer === mine!) asking.set(null);
  lift();
  return given;
}

/** The window comes the first time that proof is asked for: what draws it is large, and few pages ever ask. */
const drawn = store<ComponentType | null>(null);
const loaded = async () => {
  if (!drawn.get()) await import("./ProofWindow").then((m) => drawn.set(m.ProofWindow), () => {});
  return drawn.get() !== null;
};

/** Does what needs fresh proof. Where the last proof is missing or too old, the person is asked for it, and then it goes on by itself. */
export async function withProof<D extends Done>(work: () => Promise<D>): Promise<D> {
  undone.set(false);
  // What was pressed cannot be pressed again while it is done, and loses the keyboard by that.
  const pressed = document.activeElement, whose = turn;
  const first = await work();
  if (first.reason !== "needs_proof") return first;
  if (whose !== turn) return { outcome: "denied", reason: "left" } as D;
  try {
    const given = await askProof(wanted(first));
    if (given === null) return { outcome: "unavailable" } as D;
    return given ? await work() : { outcome: "denied", reason: "left" } as D;
  } finally {
    giveBack(pressed, whose);
  }
}

/** How often it is tried to give the keyboard back, and how long apart, in ms. */
const TRIES = 100, APART = 50;
/** Gives the keyboard back to what was pressed, once that can take it, unless it went elsewhere by then or the page of this person is gone. */
export function giveBack(to: Element | null | undefined, whose = turn, tries = TRIES) {
  setTimeout(() => {
    if (whose !== turn) return;
    const has = document.activeElement, goes = !!has?.closest(".proof");
    if (!(to instanceof HTMLElement) || !to.isConnected || (has !== document.body && !goes)) return;
    // The window keeps it until it has faded.
    if (!goes) to.focus({ preventScroll: true });
    if (document.activeElement !== to && tries > 1) giveBack(to, whose, tries - 1);
  }, APART);
}

/** A key that is still held as the window goes does not press what gets the keyboard back. */
function lift() {
  const held = (e: KeyboardEvent) => { if (e.repeat) (e.preventDefault(), e.stopPropagation()); else free(); };
  const free = () => { removeEventListener("keydown", held, true); removeEventListener("keyup", free, true); };
  addEventListener("keydown", held, true);
  addEventListener("keyup", free, true);
}

/** Whether that is being asked now, so that nothing else asks beside it. */
export const useProving = () => asking.use() !== null;

/** Where it is asked whether it is still them, over the page that needs to know. */
export function ProofAsked() {
  const Window = drawn.use();
  // What one person was asked is never put to the next.
  useEffect(() => () => { turn++; asking.get()?.answer(false); }, []);
  return Window && <Window />;
}
