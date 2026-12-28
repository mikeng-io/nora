import { useState, type ReactNode } from "react";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from "@portal/ui/alert-dialog";
import { Button } from "@portal/ui/button";
import { Facts } from "./parts";
import { p } from "./words";

/** One thing that can be done, with what it is and the way to do it. */
export const Act = ({ name, note, children }: { name: string; note: string; children?: ReactNode }) => <li><div><b>{name}</b><span className="small soft">{note}</span></div>{children}</li>;

/** Asks once more, with everything that follows from it. */
export function Sure({ name, busy, title, go, all, onSure, bad = false }: { name: string; busy: boolean; title: string; go: string; all: [string, ReactNode][]; onSure: () => void; bad?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger render={<Button variant="outline" disabled={busy} />}>{name}</AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>{title}</AlertDialogTitle><AlertDialogDescription render={<div />}><Facts all={all} /></AlertDialogDescription></AlertDialogHeader>
        <AlertDialogFooter><AlertDialogCancel>{p("do.leave")}</AlertDialogCancel><AlertDialogAction variant={bad ? "destructive" : "default"} onClick={() => { setOpen(false); onSure(); }}>{go}</AlertDialogAction></AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
