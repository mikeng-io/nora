import { KeyRound } from "lucide-react";
import { Modal } from "glisse";
import { proposed, type Managed } from "../api/proposed";
import { t } from "../i18n";
import { useAct } from "./act";
import { store } from "./store";

/** Who waits for proof, told whether it came. */
const asking = store<((given: boolean) => void) | null>(null);

/** Does what needs fresh proof. Where the last proof is missing or too old, the person is asked for it, and then it goes on by itself. */
export async function withProof(work: () => Promise<Managed>): Promise<Managed> {
  const first = await work();
  if (first.reason !== "needs_proof") return first;
  const given = await new Promise<boolean>((answer) => {
    asking.get()?.(false);
    asking.set(answer);
  });
  asking.set(null);
  return given ? work() : { outcome: "denied", reason: "left" };
}

/** Asks whether it is still them, over the page that needs to know. */
export function ProofAsked() {
  const answer = asking.use();
  const { act, busy, failure } = useAct();
  return (
    <Modal open={!!answer} onOpenChange={(open) => !open && answer?.(false)} title={t("proof.title")}>
      <div className="proof">
        <p>{t("proof.why")}</p>
        {failure}
        <button className="b pri" disabled={busy} onClick={async () => { if (await act(() => proposed.prove())) answer?.(true); }}>
          <KeyRound className="i" aria-hidden="true" />
          {t(busy ? "proof.waits" : "proof.go")}
        </button>
      </div>
    </Modal>
  );
}
