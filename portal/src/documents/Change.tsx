import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Menu } from "glisse";
import { Archive, Trash2 } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@portal/ui/dialog";
import { acted, api, type Schemas } from "../api/client";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { onlyOnce } from "../shell/Places";

type Document = Pick<Schemas["DocumentDetail"], "id" | "revision" | "state">;
type What = { kind: "archive" | "delete" } | { kind: "restore"; revision: number | null };
/** Why Nora would not, where that says what to do next. */
const WHY: Partial<Record<string, MessageKey>> = { stale_revision: "document.changedMeanwhile", not_active: "document.isArchived", no_such_document: "document.notThere", no_such_revision: "document.versionNotThere", invalid_document: "document.cannotRestore" };

/** Changes a document as it is seen here: one that has changed since stays as it is, and that is said until the page shows it. */
function useChange({ id, revision, state }: Document) {
  const client = useQueryClient();
  const { act, busy, failure } = useAct();
  const seen = [id, revision, state].join();
  const [said, setSaid] = useState<{ why: MessageKey | undefined; seen: string }>();
  /** The last one that got no answer. Asked for again it is the same one, or it might be done twice. */
  const unheard = useRef<{ op: string; body: string } | null>(null);
  const change = async (what: What) => {
    const body = JSON.stringify([id, revision, what]);
    const op = unheard.current?.body === body ? unheard.current.op : crypto.randomUUID();
    unheard.current = { op, body };
    setSaid({ why: undefined, seen });
    return act(async (person) => {
      const answer = await api.POST("/v1/files/operations", { params: { header: { "Nora-Person": person } }, body: { id: op, subject: id, observed_revision: revision, ...what } });
      const did = await acted(Promise.resolve(answer));
      if (did.outcome !== "unavailable") unheard.current = null;
      setSaid({ why: WHY[answer.data?.payload?.reason ?? ""], seen });
      return did;
    });
  };
  const again = () => client.invalidateQueries({ queryKey: ["documents"] });
  const words: ReactNode = said?.seen === seen && (said.why ? <p className="small danger" role="alert">{t(said.why)}</p> : failure);
  return { change, again, busy, words };
}

/** What is done with a document now and then. To take it away is asked once more. */
export function Actions({ of }: { of: Document }) {
  const { change, again, busy, words } = useChange(of);
  const navigate = useNavigate();
  const [asked, setAsked] = useState(false), box = useRef<HTMLDivElement>(null);
  const archive = async () => { await change({ kind: "archive" }); await again(); };
  const remove = async () => {
    // The page is left before anything is read again, or it would say that nothing is here.
    if (await change({ kind: "delete" })) await navigate({ to: "/documents", replace: true, viewTransition: true });
    await again();
  };
  return (
    <div className="doings" ref={box} onTouchEnd={onlyOnce}>
      <Menu aria-label={t("document.more")} align="end" items={[
        ...(of.state === "active" ? [{ label: t("document.archive"), icon: <Archive aria-hidden="true" />, disabled: busy, onSelect: () => void archive() }] : []),
        { label: t("document.delete"), icon: <Trash2 aria-hidden="true" />, destructive: true, disabled: busy, onSelect: () => setAsked(true) },
      ]} />
      {!asked && words}
      <Dialog open={asked} onOpenChange={setAsked}>
        <DialogContent showCloseButton={false} finalFocus={() => box.current?.querySelector("button")} onKeyDown={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>{t("document.deleteAsk")}</DialogTitle>
            <DialogDescription>{t("document.deleteNote")}</DialogDescription>
          </DialogHeader>
          {words}
          <DialogFooter>
            <Button variant="outline" onClick={() => setAsked(false)}>{t("document.keep")}</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void remove()}>{t("document.deleteYes")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** Brings back what was put away, or makes an older version the current one again. */
export function Restore({ of, version, done }: { of: Document; version?: number | undefined; done?: () => void }) {
  const { change, again, busy, words } = useChange(of);
  const restore = async () => {
    const did = await change({ kind: "restore", revision: version ?? null });
    await again();
    if (did) done?.();
  };
  return <><Button variant="outline" size="sm" disabled={busy} onClick={() => void restore()}>{t(version ? "document.restoreVersion" : "document.restore")}</Button>{words}</>;
}
