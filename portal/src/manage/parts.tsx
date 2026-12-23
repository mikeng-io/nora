import { useQueryClient } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { Action } from "../api/managed";
import { proposed, type Done, type ManageOp } from "../api/proposed";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { withProof } from "../shell/proof";

/** What is said to a room to let somebody in. Nora knows these words as they are, in every language. */
export const REGISTER = "!!!member register @name", ADD = "!!!member add @name", REMOVE = "!!!member remove @name";

/** Why Nora did not do it, in words. */
const WHY: Partial<Record<string, MessageKey>> = {
  finishing: "manage.why.finishing",
  last_administrator: "manage.why.lastAdministrator",
  no_second_factor: "manage.why.noSecondFactor",
  no_such_subject: "manage.why.noSuchSubject",
  not_allowed: "manage.why.notAllowed",
  own_management: "manage.why.ownManagement",
  stale_revision: "manage.why.staleRevision",
  subject_without_second_factor: "manage.why.subjectWithoutSecondFactor",
};

/** Does some management operations one after another, and stops at the first that is not done. `still` says so where something else allows what was not to be allowed any more, or where that could not be told. */
export function useManage() {
  const client = useQueryClient(), { act, busy, failure } = useAct(WHY);
  const [still, setStill] = useState<MessageKey | null>(null);
  const run = async (ops: ManageOp[], wanted: readonly Action[]): Promise<Done> => {
    let left: Action[] = [], untold: Action[] = [];
    const out = ops.flatMap((op) => (op.kind === "deny" ? op.actions : []));
    for (const [i, op] of ops.entries()) {
      const id = crypto.randomUUID(), done = await withProof(() => proposed.manage(id, op));
      // One that Nora has begun she finishes by herself, but the steps after it were never sent.
      if (done.outcome === "incomplete" && i === ops.length - 1) return { outcome: "incomplete", reason: "finishing" };
      if (done.outcome !== "complete") return i ? { outcome: "incomplete" } : done;
      const rest = (all: Action[]) => all.filter((a) => !op.actions.includes(a));
      left = [...rest(left), ...(done.still ?? [])];
      // A deny always wins, so after one there is nothing left to be told.
      untold = [...rest(untold), ...(op.kind === "retract_allow" && done.still === null ? op.actions.filter((a) => !out.includes(a)) : [])];
    }
    const other = (a: Action) => !wanted.includes(a);
    setStill(left.some(other) ? "manage.still" : untold.some(other) ? "manage.stillUntold" : null);
    return { outcome: "complete" };
  };
  const manage = (ops: ManageOp[], wanted: readonly Action[]) => act(async () => {
    setStill(null);
    // Also what was refused or got no answer may have changed what stands.
    try { return await run(ops, wanted); } finally { await client.invalidateQueries({ queryKey: ["managed"] }); }
  });
  return { manage, busy, failure, still };
}

/** Says what an act will do before it is done, where that is more than it seems, or why it cannot be done. */
export function Sure({ children, go, busy, onGo, onLeave }: { children: ReactNode; go: string | null; busy: boolean; onGo: () => void; onLeave: () => void }) {
  return (
    <div className="leave swap" role="alert">
      <p className="small">{children}</p>
      <div>
        {go && <button type="button" className="b bad sm" disabled={busy} onClick={onGo}>{go}</button>}
        <button type="button" className="b q sm" onClick={onLeave}>{t("manage.leaveIt")}</button>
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

function Words({ children }: { children: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button type="button" className="tell" onClick={() => void navigator.clipboard.writeText(children).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); })}>
      <span lang="en">{children}</span>
      {copied ? <Check className="i" aria-hidden="true" /> : <Copy className="i" aria-hidden="true" />}
      <span className="sr" role="status">{t(copied ? "talk.copied" : "talk.copy")}</span>
    </button>
  );
}
