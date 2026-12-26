import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useId } from "react";
import { Button } from "@portal/ui/button";
import { Dialog, DialogClose, DialogContent, DialogTitle } from "@portal/ui/dialog";
import { api, needsProof, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { AppCode } from "../gate/AppCode";
import { CodeSteps, codesTo } from "../gate/CodeSteps";
import { Passkey, type End } from "../gate/Passkey";
import { Provider, providersOf } from "../gate/Provider";
import { canPasskey } from "../gate/webauthn";
import { t } from "../i18n";
import { ReadNotice } from "../threads/ReadNotice";
import { asking, wanted, type Wanted } from "./proof";
import { askAgain } from "./session";
import { Waiting } from "./states";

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

/** Asks whether it is still them, over the page that needs to know. */
export function ProofWindow() {
  const waiting = asking.use(), leave = () => waiting?.answer(false);
  return (
    <Dialog open={!!waiting} onOpenChange={(open) => { if (!open) leave(); }}>
      {/* What is pressed in here is not for the page that it lies over. */}
      <DialogContent className="proof" showCloseButton={false} onKeyDown={(e) => e.stopPropagation()}>
        <DialogTitle>{t("proof.title")}</DialogTitle>
        {waiting && <Ways {...waiting} done={() => waiting.answer(true)} />}
        <Button variant="ghost" size="lg" onClick={leave}>{t("proof.leave")}</Button>
        <DialogClose render={<Button variant="ghost" size="icon" />} aria-label={t("proof.close")}><X aria-hidden="true" /></DialogClose>
      </DialogContent>
    </Dialog>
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
