import { Check, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { Action } from "../api/managed";
import { proposed, type ManageOp } from "../api/proposed";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { withProof } from "../shell/proof";

/** Does some management operations one after another, and stops at the first that is not done. `still` is whether something else allows what was not to be allowed any more. */
export function useManage() {
  const { act, busy, failure } = useAct();
  const [still, setStill] = useState(false);
  const manage = (ops: ManageOp[], wanted: readonly Action[]) => act(async () => {
    let left: Action[] = [];
    setStill(false);
    for (const [i, op] of ops.entries()) {
      const id = crypto.randomUUID(), done = await withProof(() => proposed.manage(id, op));
      if (done.outcome !== "complete") return i ? { outcome: "incomplete" } : done;
      left = [...left.filter((a) => !op.actions.includes(a)), ...(done.still ?? [])];
    }
    setStill(left.some((a) => !wanted.includes(a)));
    return { outcome: "complete" };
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

/** Words to be said to Nora in a room, to take along. */
export function ToSay({ title, note, words }: { title: string; note: string; words: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <section className="another">
      <h2>{title}</h2>
      <p className="soft">{note}</p>
      <button type="button" className="tell" onClick={() => void navigator.clipboard.writeText(words).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); })}>
        <span>{words}</span>
        {copied ? <Check className="i" aria-hidden="true" /> : <Copy className="i" aria-hidden="true" />}
        <span className="sr" role="status">{t(copied ? "talk.copied" : "talk.copy")}</span>
      </button>
    </section>
  );
}
