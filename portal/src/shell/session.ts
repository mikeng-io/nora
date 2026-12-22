// Who the page is shown to. No private page opens and no read leaves before that is known, and nothing
// is sent while it is in doubt. When it changes, nothing the last person saw, chose or wrote stays.
import { onlineManager } from "@tanstack/react-query";
import type { Me } from "../api/proposed";
import { startView, view } from "../circle/moment";
import { talk } from "../conversation/state";
import { writtenBy } from "../conversation/unsent";
import { attempt, store } from "./store";

type Session = {
  /** Null while it is being asked. */
  person: string | null;
  /** What Nora said of them. Null when she could not be asked, and they are only who was here last. */
  me: Me | null;
  /** Whether she has said so since the last time anything could have changed it. */
  sure: boolean;
  /** How often it had to be asked anew. An answer to an earlier asking is about somebody who may have left. */
  asking: number;
};
export const session = store<Session>({ person: null, me: null, sure: false, asking: 0 });
export const useMe = (): Me | null => session.use().me;

/** Who was signed in here last. Signing out forgets it, and so does the page where one signs in. */
const LAST = "nora/last";

function become(next: Partial<Session> & Pick<Session, "person">) {
  const was = session.get();
  if (next.person !== was.person) {
    talk.about.set(null);
    view.set(startView);
    writtenBy(next.person);
  }
  session.set({ ...was, ...next });
}

/** Nora said who is signed in. */
export function present(me: Me) {
  attempt(() => localStorage.setItem(LAST, me.person.id), undefined);
  become({ person: me.person.id, me, sure: true });
}

/** She has to say it again before anything more is sent. */
export function doubt() {
  if (session.get().sure) session.set({ ...session.get(), sure: false });
}

/** She cannot be asked: it is whoever was here last, since no one has signed in since. Only their own words are shown. */
export function recall() {
  if (session.get().person !== null) return;
  const last = attempt(() => localStorage.getItem(LAST), null);
  if (last) become({ person: last, me: null, sure: false });
}

/** It may be somebody else by now, so the page is nobody's until she says. */
export const askAgain = () => become({ person: null, me: null, sure: false, asking: session.get().asking + 1 });

export function signedOut() {
  attempt(() => localStorage.removeItem(LAST), undefined);
  askAgain();
}

/** Someone signed out or in on another page of this device. */
export function onOthers(changed: () => void): () => void {
  const on = (e: StorageEvent) => {
    const { person } = session.get();
    if (person !== null && (e.key === null || (e.key === LAST && e.newValue !== person))) changed();
  };
  addEventListener("storage", on);
  return () => removeEventListener("storage", on);
}

// Every read waits until Nora has said who asks; the read of that itself does not.
onlineManager.setEventListener((set) => {
  const tell = () => set(navigator.onLine && session.get().me !== null);
  tell();
  addEventListener("online", tell);
  addEventListener("offline", tell);
  const off = session.subscribe(tell);
  return () => (off(), removeEventListener("online", tell), removeEventListener("offline", tell));
});
