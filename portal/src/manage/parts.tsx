import { useQueryClient } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Checkbox } from "@portal/ui/checkbox";
import { SignedOut, type Schemas } from "../api/client";
import type { Action, Place } from "../api/managed";
import type { Done } from "../api/proposed";
import { submit } from "../api/submit";
import { listed, t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { withProof } from "../shell/proof";
import { clock } from "../time";
import type { ManageOp } from "./access";
import { told } from "./Board";

/** What is said to a room to let somebody in. Nora knows these words as they are, in every language. */
export const REGISTER = "!!!member register @name", ADD = "!!!member add @name", REMOVE = "!!!member remove @name";

/** Why Nora did not do it, in words. */
const WHY: Partial<Record<string, MessageKey>> = {
  begun: "manage.why.begun",
  finishing: "manage.why.finishing",
  last_administrator: "manage.why.lastAdministrator",
  no_second_factor: "manage.why.noSecondFactor",
  no_such_subject: "manage.why.noSuchSubject",
  not_allowed: "manage.why.notAllowed",
  own_management: "manage.why.ownManagement",
  stale_revision: "manage.why.staleRevision",
  untold: "manage.why.untold",
  subject_without_second_factor: "manage.why.subjectWithoutSecondFactor",
};

/** What is to be changed for somebody in one place: its steps, what is allowed after them all, and what stood when it was decided. `confirmed` says again that one's own last right goes. `proofs` are what somebody signs in with who looked after nothing until now, and `theirs` which of them they said are their own. */
export type Plan = { place: Place; ops: ManageOp[]; wanted: readonly Action[]; revision: string; confirmed?: boolean; proofs?: Schemas["SubjectProofItem"][]; theirs?: string[] };
/** How it ended: done, or to be said again because one's own last right goes, or begun by Nora, who finishes it by herself, or what is left to do once they said what is theirs. Null is anything else. */
type End = "done" | "last" | "finishing" | Plan | null;

const ACTIONS: Record<Action, MessageKey> = { speak: "manage.choice.talk", view: "manage.choice.look", direct: "manage.privately", manage_members: "manage.keeps.members", manage_grants: "manage.keeps.grants", manage_rooms: "manage.keeps.rooms", manage_settings: "manage.keeps.settings", manage_credentials: "manage.keeps.credentials", delegate: "manage.keeps.delegate" };
/** What is given or taken in words, each by itself. */
export const inWords = (actions: readonly Action[]) => (Object.keys(ACTIONS) as Action[]).filter((a) => actions.includes(a)).map((a) => t(ACTIONS[a]));

/** Makes a change step by step, each on what the step before left, and stops at the first that is not done. */
export function useManage() {
  const client = useQueryClient(), { act, busy, failure } = useAct(WHY);
  const [still, setStill] = useState<string | null>(null), [partly, setPartly] = useState(false);
  const manage = async (plan: Plan): Promise<End> => {
    const { ops, wanted, confirmed, theirs } = plan, out = ops.flatMap((op) => (op.kind === "deny" ? op.actions : []));
    let end: End = null;
    setStill(null);
    setPartly(false);
    const run = async (person: string): Promise<Done> => {
      let left: Action[] = [], untold: Action[] = [], revision: string | null | undefined = plan.revision;
      for (const [i, { kind, subject, actions, place }] of ops.entries()) {
        // Without a name for what stands now the next step would be taken blindly.
        if (!revision) return { outcome: "incomplete" };
        const asked = { effect: kind.endsWith("allow") ? "allow" as const : "deny" as const, subject, actions, resource: place, revision };
        let said: Schemas["ManagementOperationItem"] | undefined;
        const done = await withProof(async () => {
          const answer = await submit("/v1/management/operations", person, kind.startsWith("retract") ? { kind: "retract", ...asked, confirmed: !!confirmed } : { kind: "grant", ...asked, their_proofs: theirs ?? null }).catch((e): Done & { payload?: undefined } => {
            // Lost on the way at a later step, it still has to be said that the steps before were done.
            if (e instanceof SignedOut) throw e;
            return { outcome: "unavailable" };
          });
          said = answer.payload as typeof said;
          return answer;
        });
        if (done.outcome === "incomplete") {
          end = "finishing";
          return { outcome: "incomplete", reason: i === ops.length - 1 ? "finishing" : "begun" };
        }
        if (done.reason === "own_last_management_action" && !confirmed) {
          end = "last";
          return { outcome: "denied", reason: "left" };
        }
        if (done.reason === "subject_proofs_unconfirmed" && said?.proofs) {
          end = { ...plan, ops: ops.slice(i), revision, proofs: said.proofs };
          return { outcome: "denied", reason: "left" };
        }
        if (done.outcome !== "complete") {
          if (!i) return done;
          // The step may have been taken all the same.
          if (done.outcome === "unavailable") return { ...done, reason: "untold" };
          if (!done.reason || !WHY[done.reason]) return { outcome: "incomplete" };
          setPartly(true);
          return done;
        }
        const rest = (all: Action[]) => all.filter((a) => !actions.includes(a));
        left = [...rest(left), ...(said?.still ?? [])];
        // A deny always wins, so after one there is nothing left to be told.
        untold = [...rest(untold), ...(kind === "retract_allow" && !said?.still ? actions.filter((a) => !out.includes(a)) : [])];
        revision = said?.revision;
      }
      const other = (a: Action) => !wanted.includes(a), stands = left.filter(other);
      setStill(stands.length ? t("manage.still", { what: listed(inWords(stands)) }) : untold.some(other) ? t("manage.stillUntold") : null);
      return { outcome: "complete" };
    };
    // Also what was refused or got no answer may have changed what stands.
    const done = await act(async (person) => { try { return await run(person); } finally { await client.invalidateQueries({ queryKey: ["managed"] }); } });
    return done ? "done" : end;
  };
  return { manage, busy, still, failure: <>{partly && failure && <p className="small danger">{t("manage.partly")}</p>}{failure}</> };
}

const WILL: Record<ManageOp["kind"], MessageKey> = { allow: "manage.will.give", retract_allow: "manage.will.take", deny: "manage.will.shut", retract_deny: "manage.will.back" };

/** Says who gets or loses what and where, before it is done, with what follows from it where that is more than it seems; or why it cannot be done. */
export function Sure({ children, plan, places, name, go, busy, held = false, onGo, onLeave }: { children?: ReactNode; plan: Plan; places: Place[]; name: string; go: string | null; busy: boolean; /** Whether it is still asked here while that is on its way, and then it can't be left. */ held?: boolean; onGo: (theirs?: string[]) => void; onLeave: () => void }) {
  const [theirs, setTheirs] = useState<string[]>([]);
  const box = useRef<HTMLDivElement>(null), takes = plan.ops.some((op) => op.kind === "deny" || op.kind === "retract_allow");
  // The board is a box of its own height, so what is asked at its edge would open out of sight.
  useEffect(() => void box.current?.scrollIntoView?.({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" }), []);
  return (
    <div className="leave swap" ref={box} role="alert" data-gives={!takes || undefined}>
      {go && <ul className="will">{plan.ops.map((op) => <li key={op.kind}>{t(WILL[op.kind], { name, what: listed(inWords(op.actions)), place: told(places, plan.place) })}</li>)}</ul>}
      {children && <p className="small">{children}</p>}
      {plan.proofs && (
        <ul className="theirs">{plan.proofs.map((p) => (
          <li key={p.id}><label>
            <Checkbox checked={theirs.includes(p.id)} onCheckedChange={(on) => setTheirs(on ? [...theirs, p.id] : theirs.filter((id) => id !== p.id))} />
            <span>{t(p.kind === "passkey" ? "manage.theirs.passkey" : "you.app")} <span className="small soft">{t("you.added", { time: clock(p.added_at) })}</span></span>
          </label></li>
        ))}</ul>
      )}
      <div>
        {go && <Button variant={takes ? "destructive" : "default"} size="sm" disabled={busy || (!!plan.proofs && !theirs.length)} onClick={() => onGo(plan.proofs && theirs)}>{go}</Button>}
        <Button variant="ghost" size="sm" autoFocus={!!plan.confirmed} disabled={held && busy} onClick={onLeave}>{t("manage.leaveIt")}</Button>
      </div>
    </div>
  );
}

const NEW = "to-say";
/** Goes to the words that are said to a room. */
export function toNew() {
  const to = document.getElementById(NEW)!;
  to.parentElement!.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
  to.focus({ preventScroll: true });
}

/** Words to be said to a room, to take along, each with what it does. */
export function ToSay({ title, note, lines }: { title: string; note: string; lines: { words: string; does: string }[] }) {
  return (
    <section className="another">
      <h2 id={NEW} tabIndex={-1}>{title}</h2>
      <p className="soft">{note}</p>
      <ol>{lines.map((line) => <li key={line.words}><Words>{line.words}</Words><span className="small soft">{line.does}</span></li>)}</ol>
    </section>
  );
}

/** Some words to take along, exactly as they are to be said. */
export function Words({ children }: { children: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button type="button" className="tell" onClick={() => void navigator.clipboard.writeText(children).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); })}>
      <span lang="en">{children}</span>
      {copied ? <Check className="i" aria-hidden="true" /> : <Copy className="i" aria-hidden="true" />}
      <span className="sr" role="status">{t(copied ? "talk.copied" : "talk.copy")}</span>
    </button>
  );
}
