import { KeyRound } from "lucide-react";
import { Modal } from "glisse";
import { useEffect } from "react";
import { SignedOut } from "../api/client";
import { sampled } from "../api/demo";
import { proposed, type Done, type ProofStep } from "../api/proposed";
import { own } from "../api/queries";
import { CodeSteps } from "../gate/CodeSteps";
import { t } from "../i18n";
import { useAct } from "./act";
import { doubt, present, session, signedOut } from "./session";
import { store } from "./store";

/** Who waits for proof, told whether it came, and how Nora wants it. */
const asking = store<{ answer: (given: boolean) => void; step: ProofStep } | null>(null);

/** Of whom Nora could not say that it was still them, so that they are told once the page is theirs again. */
const unsaid = store<string | null>(null);

/** Does what needs fresh proof. Where the last proof is missing or too old, the person is asked for it, and then it goes on by itself. */
export async function withProof(work: () => Promise<Done>): Promise<Done> {
  const first = await work();
  if (first.reason !== "needs_proof") return first;
  const given = await new Promise<boolean>((answer) => {
    asking.get()?.answer(false);
    asking.set({ answer, step: first.step ?? "second_factor" });
  });
  asking.set(null);
  return given ? work() : { outcome: "denied", reason: "left" };
}

/** Who Nora says is signed in. One answer that got lost would cost the whole page, so she is asked again for a moment; null when she never says. */
async function whoNow() {
  for (const end = Date.now() + 2_000; ;) {
    try {
      return (await own()).payload;
    } catch (e) {
      if (e instanceof SignedOut || Date.now() > end) return null;
      await new Promise((go) => setTimeout(go, 600));
    }
  }
}

/** Whether the page's person is the one who signed in just now. Unless Nora says so the page is nobody's, and nothing is read for it meanwhile. */
async function stillThem(): Promise<boolean> {
  const { person } = session.get();
  doubt();
  const me = await whoNow();
  const same = me !== null && me.person.id === person && session.get().person === person;
  if (same) present(me);
  else {
    if (!me) unsaid.set(person);
    signedOut();
  }
  return same;
}

/** Asks whether it is still them, over the page that needs to know. */
export function ProofAsked() {
  const waiting = asking.use();
  const { person } = session.use();
  const told = unsaid.use(), lost = person !== null && told === person;
  const leave = () => (unsaid.set(null), waiting?.answer(false));
  const proved = () => stillThem().then(waiting?.answer);
  // What one person was asked is never put to the next.
  useEffect(() => () => asking.get()?.answer(false), []);
  return (
    <Modal open={!!waiting || lost} onOpenChange={(open) => !open && leave()} title={t(waiting ? "proof.title" : "proof.lostTitle")}>
      <div className="proof">
        <p>{t(waiting ? "proof.why" : "proof.lost")}</p>
        {waiting?.step === "sign_in" ? <CodeSteps done={proved} go={t("proof.code")} />
          // Nora has no way yet to be shown a passkey or a second factor here.
          : waiting && (sampled ? <Passkey done={proved} /> : <p className="soft" role="status">{t("proof.notYet")}</p>)}
        <button className="b q" onClick={leave}>{t(waiting ? "proof.leave" : "proof.seen")}</button>
      </div>
    </Modal>
  );
}

function Passkey({ done }: { done: () => Promise<unknown> }) {
  const { act, busy, failure } = useAct();
  return (
    <>
      {failure}
      <button className="b pri" disabled={busy} onClick={async () => { if (await act(() => proposed.prove())) await done(); }}>
        <KeyRound className="i" aria-hidden="true" />
        {t(busy ? "proof.waits" : "proof.go")}
      </button>
    </>
  );
}
