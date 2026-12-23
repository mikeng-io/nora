import { KeyRound } from "lucide-react";
import { Modal } from "glisse";
import { useEffect } from "react";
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

/** Whether the page's person is the one who signed in just now. Unless Nora says so the page is nobody's, and nothing is read for it meanwhile. */
async function stillThem(): Promise<boolean> {
  const { person } = session.get();
  doubt();
  const me = await own().then((said) => said.payload, () => null);
  const same = me !== null && me.person.id === person && session.get().person === person;
  if (same) present(me);
  else signedOut();
  return same;
}

/** Asks whether it is still them, over the page that needs to know. */
export function ProofAsked() {
  const waiting = asking.use();
  const leave = () => waiting?.answer(false);
  // What one person was asked is never put to the next.
  useEffect(() => () => asking.get()?.answer(false), []);
  return (
    <Modal open={!!waiting} onOpenChange={(open) => !open && leave()} title={t("proof.title")}>
      <div className="proof">
        <p>{t("proof.why")}</p>
        {waiting?.step === "sign_in" ? <CodeSteps done={() => void stillThem().then(waiting.answer)} leave={leave} go={t("proof.code")} other={t("proof.leave")} />
          // Nora has no way yet to be shown a passkey or a second factor here.
          : waiting && (sampled ? <Passkey done={() => waiting.answer(true)} /> : <p className="note bad" role="status">{t("proof.notYet")}</p>)}
      </div>
    </Modal>
  );
}

function Passkey({ done }: { done: () => void }) {
  const { act, busy, failure } = useAct();
  return (
    <>
      {failure}
      <button className="b pri" disabled={busy} onClick={async () => { if (await act(() => proposed.prove())) done(); }}>
        <KeyRound className="i" aria-hidden="true" />
        {t(busy ? "proof.waits" : "proof.go")}
      </button>
    </>
  );
}
