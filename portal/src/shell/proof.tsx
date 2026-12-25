import { useQuery } from "@tanstack/react-query";
import { Modal } from "glisse";
import { useEffect, useId } from "react";
import { api, needsProof, type Schemas } from "../api/client";
import type { Act, Done, ProofWay } from "../api/proposed";
import { q } from "../api/queries";
import { AppCode } from "../gate/AppCode";
import { CodeSteps, codesTo } from "../gate/CodeSteps";
import { Passkey, type End } from "../gate/Passkey";
import { Provider, providersOf } from "../gate/Provider";
import { undone } from "../gate/returned";
import { canPasskey } from "../gate/webauthn";
import { t } from "../i18n";
import { ReadNotice } from "../threads/ReadNotice";
import { askAgain } from "./session";
import { Waiting } from "./states";
import { store } from "./store";

/** Each way that Nora names for this person. `signIn`: signing in once more does as well, though she may name no way, as where she sends no codes. `atHost`: they have none yet, and may not set up the first one here. */
type Wanted = { ways: ProofWay[]; signIn?: boolean; atHost: boolean };
/** Who waits for proof, told whether it came, and how Nora wants it. */
const asking = store<(Wanted & { answer: (given: boolean) => void }) | null>(null);

const wanted = ({ steps, step, atHost }: Act): Wanted => ({ ways: steps ?? [step === "sign_in" ? "code" : "passkey"], signIn: step === "sign_in", atHost: !!atHost });

/** Asks for proof and says whether it was given. */
export async function askProof(want: Wanted): Promise<boolean> {
  let mine: (given: boolean) => void;
  const given = await new Promise<boolean>((answer) => {
    asking.get()?.answer(false);
    asking.set({ ...want, answer: (mine = answer) });
  });
  // Another question may stand there by now, whose window this must not close.
  if (asking.get()?.answer === mine!) asking.set(null);
  return given;
}

/** Does what needs fresh proof. Where the last proof is missing or too old, the person is asked for it, and then it goes on by itself. */
export async function withProof<D extends Done>(work: () => Promise<D>): Promise<D> {
  undone.set(false);
  const first = await work();
  if (first.reason !== "needs_proof") return first;
  return (await askProof(wanted(first))) ? work() : { outcome: "denied", reason: "left" } as D;
}

/** Has Nora check what was shown. It proves the session of this browser and opens no other. Whoever that is by now, what goes on after it names the one it is for, so it is never done for somebody else. */
async function prove(body: Schemas["sign_in.proof.request"]): Promise<End> {
  const r = await api.POST("/v1/sign-in/proof", { body }).catch(() => null);
  if (r?.data) return "in";
  const status = r?.response.status, other = needsProof(r?.error), now = asking.get();
  if (status === 401) askAgain();
  // They set up something stronger meanwhile, so she wants that.
  else if (other && now) asking.set({ ...now, ...wanted(other) });
  else if (status === 400 || (status === 403 && (r?.error as { error?: string }).error === "refused")) return "refused";
  return "away";
}

/** Whether that is being asked now, so that nothing else asks beside it. */
export const useProving = () => asking.use() !== null;

/** Asks whether it is still them, over the page that needs to know. */
export function ProofAsked() {
  const waiting = asking.use(), leave = () => waiting?.answer(false);
  // What one person was asked is never put to the next.
  useEffect(() => () => asking.get()?.answer(false), []);
  return (
    <Modal open={!!waiting} onOpenChange={(open) => !open && leave()} title={t("proof.title")}>
      <div className="proof">
        {waiting && <Ways {...waiting} done={() => waiting.answer(true)} />}
        <button className="b q" onClick={leave}>{t("proof.leave")}</button>
      </div>
    </Modal>
  );
}

function Ways({ ways, signIn, atHost, done }: Wanted & { done: () => void }) {
  const passkey = ways.includes("passkey"), here = ways.filter((w) => w !== "passkey" || canPasskey());
  if (atHost && ways.includes("host_code")) return (
    <>
      <p>{t("proof.atHost")}</p>
      <AppCode host go={t("proof.code")} check={(code) => prove({ kind: "host_code", code })} done={done} />
    </>
  );
  if (signIn) return <BySignIn codes={ways.includes("code")} done={done} />;
  if (!here.length) return <p role="status">{t(atHost ? "proof.atHost" : passkey ? "proof.oldBrowser" : "proof.noWay")}</p>;
  return (
    <>
      <p>{t("proof.why")}</p>
      {here.includes("passkey") && <Passkey go="proof.go" check={(shown) => prove({ kind: "passkey", ...shown })} done={done} />}
      {here.includes("second_factor") && <AppCode go={t("proof.code")} check={(code) => prove({ kind: "second_factor", code })} done={done} />}
    </>
  );
}

/** Signing in once more, with a code or at a platform. The platform's page takes the place of this one, so what waits here ends and is done only once it is asked for again. */
function BySignIn({ codes, done }: { codes: boolean; done: () => void }) {
  const ways = useQuery(q.ways), to = codes ? codesTo(ways.data?.code_platforms ?? []) : [], providers = providersOf(ways.data?.providers), note = useId();
  if (!ways.data) return ways.error ? <ReadNotice error={ways.error} what={t("read.ways")} /> : <Waiting what={t("read.ways")} />;
  // She sends codes here, but not now, as no app works. It is asked again by itself.
  const held = codes && ways.data.codes_unavailable;
  if (!to.length && !providers.length && !held) return <p role="status">{t("proof.noWay")}</p>;
  return (
    <>
      <p>{t("proof.why")}</p>
      {(to.length > 0 || held) && <CodeSteps to={to} without={!providers.length && <p className="note" role="status">{t("proof.held")}</p>} check={(shown) => prove({ kind: "code", ...shown })} done={done} go={t("proof.code")} />}
      {providers.length > 0 && <p id={note} className="small soft">{[...providers.map((p) => t("provider.whose", { platform: t(`platform.${p}`) })), t("proof.again")].join(t("join.sentences"))}</p>}
      {providers.map((p) => <Provider key={p} of={p} go="proof.provider" next={location.pathname + location.search + location.hash} inside again about={note} />)}
    </>
  );
}
