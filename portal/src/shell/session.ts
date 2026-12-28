// Who the page is shown to. No private page opens before that is known, and nothing is read or sent
// while it is in doubt. When it changes, nothing the last person saw, chose or wrote stays.
import { focusManager, onlineManager, useQuery } from "@tanstack/react-query";
import { Unserved } from "../api/client";
import type { Me } from "../api/proposed";
import { q } from "../api/queries";
import { startView, view } from "../circle/moment";
import { asLeft } from "../conversation/state";
import { writtenBy } from "../conversation/unsent";
import { undone } from "../gate/returned";
import { forgetMaps } from "../map/pieces";
import { group } from "../threads/group";
import { useLater } from "./calm";
import { chosen } from "../manage/chosen";
import { hush } from "./push";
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
/** Whether they look after anything. The control panel is open to them then, and not named to anybody else. */
export const useManages = () => !!useQuery(q.places).data?.payload?.items.length;
/** Whether the menu names it. A fault is no word of hers that there is nothing, so while she cannot say it stays, and the page tells what is wrong. */
export function useManageNamed(): boolean {
  const { data, error } = useQuery({ ...q.places, ...useLater() });
  return !!data?.payload?.items.length || (!data && !!error && !(error instanceof Unserved));
}

/** Who was signed in here last. Signing out forgets it, and so does the page where one signs in. */
const LAST = "nora/last";
/** Another value each time someone signs out or in, so that it shows even when nobody was here before. */
const TURN = "nora/turn";
/** What it begins with where a session ended by itself, so that the other open pages can say so too. */
const ENDED = "ended ";
export const endedItself = () => attempt(() => localStorage.getItem(TURN)?.startsWith(ENDED) === true, false);
const last = () => attempt(() => localStorage.getItem(LAST), null);
/** What the device says of both now; undefined where it refuses to. Every open page of the device shares it. */
const said = () => attempt(() => JSON.stringify([LAST, TURN].map((key) => localStorage.getItem(key))), undefined);
/** What it said when this page last looked. Once that has changed, whatever was asked before was asked for somebody else. */
let seen = said();
const moved = () => said() !== seen;

function become(next: Partial<Session> & Pick<Session, "person">) {
  const was = session.get();
  if (next.person !== was.person) {
    view.set(startView);
    group.set(null);
    chosen.set(null);
    writtenBy(next.person);
    asLeft();
  }
  session.set({ ...was, ...next });
}

/** Nora said who is signed in. */
export function present(me: Me) {
  if (moved()) return askAgain();
  attempt(() => localStorage.setItem(LAST, me.person.id), undefined);
  seen = said();
  become({ person: me.person.id, me, sure: true });
}

/** She has to say it again before anything more is sent. */
export function doubt() {
  if (session.get().sure) session.set({ ...session.get(), sure: false });
}

/** She cannot be asked: it is whoever was here last, since no one has signed in since. Only their own words are shown. */
export function recall() {
  if (session.get().person !== null) return;
  seen = said();
  const person = last();
  if (person) become({ person, me: null, sure: false });
}

/** It may be somebody else by now, so the page is nobody's until she says. */
export function askAgain() {
  seen = said();
  // What one person wanted to do is never told to the next.
  undone.set(false);
  become({ person: null, me: null, sure: false, asking: session.get().asking + 1 });
}

/** Whether the last one here never signed out. Where nobody is signed in all the same, their session ended by itself. */
export const neverLeft = () => last() !== null;

/** Who was asked on this device about their face since they signed in, so that a page loaded anew does not ask again. */
const FACES = "nora/faces-asked";
export const facesAsked = {
  /** This person's stay here, which is another one each time they sign in. */
  stay: (person: string) => `${person} ${attempt(() => localStorage.getItem(TURN), null)}`,
  of: (stay: string) => attempt(() => localStorage.getItem(FACES) === stay, false),
  keep: (stay: string) => attempt(() => localStorage.setItem(FACES, stay), undefined),
};

/** That somebody is about to write to Nora from their first chat account, and until when (../panel/waits.ts). */
export const FIRST = "nora/first-account";

/** Someone leaves, or is about to come. `ended`: nobody asked for it, their session ended by itself. */
export function signedOut(ended = false) {
  for (const key of [LAST, FACES, FIRST]) attempt(() => localStorage.removeItem(key), undefined);
  attempt(() => localStorage.setItem(TURN, `${ended ? ENDED : ""}${crypto.randomUUID()}`), undefined);
  // Nora forgets the device with its session; the browser gives up its half, so nothing rings for somebody who left.
  void hush();
  void forgetMaps();
  askAgain();
}

/** Someone signed out or in on another page of this device. */
export function onOthers(): () => void {
  const on = () => { if (moved()) askAgain(); };
  addEventListener("storage", on);
  return () => removeEventListener("storage", on);
}

/** Resolves once it is sure who is here: false when it stays in doubt, or when they turn out to be somebody else. */
export function certain(patience = 5_000): Promise<boolean> {
  const { person, sure } = session.get();
  if (sure) return Promise.resolve(true);
  return new Promise((resolve) => {
    const end = (answer: boolean) => { clearTimeout(timer); off(); resolve(answer); };
    const timer = setTimeout(() => end(false), patience);
    const off = session.subscribe(() => {
      const now = session.get();
      if (now.person !== person) end(false);
      else if (now.sure) end(true);
    });
  });
}

/** The page was left and is looked at again. Somebody else may have used the device meanwhile. */
function back() {
  if (moved()) askAgain();
  else doubt();
}

focusManager.setEventListener((look) => {
  const on = () => { if (document.visibilityState === "visible") back(); look(); };
  const restored = (e: PageTransitionEvent) => { if (e.persisted) on(); };
  addEventListener("visibilitychange", on);
  addEventListener("pageshow", restored);
  return () => (removeEventListener("visibilitychange", on), removeEventListener("pageshow", restored));
});

// Every read waits while it is in doubt who asks; the read of that itself does not.
onlineManager.setEventListener((set) => {
  const tell = () => set(navigator.onLine && session.get().sure);
  tell();
  addEventListener("online", tell);
  addEventListener("offline", tell);
  const off = session.subscribe(tell);
  return () => (off(), removeEventListener("online", tell), removeEventListener("offline", tell));
});
