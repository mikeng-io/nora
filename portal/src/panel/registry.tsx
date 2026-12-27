import { useRef, useState, type RefObject } from "react";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@portal/ui/alert-dialog";
import type { Came, Registry } from "../api/change";
import { known } from "../api/client";
import { managesRooms, type Place } from "../api/managed";
import type { Effects, Shared } from "../api/panel";
import { listed, t } from "../i18n";
import { nameOf } from "../manage/Board";
import { keepName } from "../manage/Opened";
import { useChange } from "./change";
import { p, pn, type Word } from "./words";
import { en } from "./words/en";

/** Where one group, server or room is by itself. */
export const addressOfPlace = (id: string) => `/panel/rooms/${encodeURIComponent(id)}`;
/** Whether Nora can change it here and the one who looks may ask for it. While the host's file holds the rooms she names no revision and no tool servers, so nothing is offered that could only be refused. */
export const changes = (place: Place | undefined): boolean => managesRooms(place) && (place!.kind === "instance" ? !!place!.tool_servers : !!place!.revision);
/** Why there is nothing to change on one. */
export const whyNot = (place: Place) => p(managesRooms(place) ? "rooms.atHost" : "rooms.notYours");

/** Changes a group, a server or a room. Where that does more than was asked for Nora says so first and changes nothing: `back` is what she said, and `mean` tells her that just this is meant all the same. `drafts`: it is a form that keeps what is meant, and says itself what somebody else made of it meanwhile. */
export function useRegistry(drafts = false) {
  const [back, setBack] = useState<{ asked: Registry; effects: Effects; /** Whether these are others than those that somebody said yes to. */ anew: boolean } | null>(null), last = useRef<{ what: string; id: string } | null>(null);
  const { ask: change, busy, noted, says, forget } = useChange(({ reason }) => (reason === "unconfirmed" ? null : drafts && reason === "stale_revision" ? p("rooms.why.first") : `rooms.why.${reason}` in en ? p(`rooms.why.${reason}` as Word) : undefined), drafts);
  const ask = async (asked: Registry): Promise<Came | null> => {
    const what = JSON.stringify({ ...asked, confirmed: undefined });
    // The same asked again is the same one until it was answered for good.
    if (last.current?.what !== what) last.current = { what, id: crypto.randomUUID() };
    const came = await change(asked, last.current.id), { effects } = came?.payload ?? {}, open = came?.reason === "unconfirmed";
    setBack(open && effects ? { asked, effects, anew: "confirmed" in asked } : null);
    if (came && known(came) && !open) last.current = null;
    return came;
  };
  return { ask, busy, noted, says, forget, back, mean: () => (back ? ask({ ...back.asked, confirmed: back.effects.digest } as Registry) : Promise.resolve(null)), leave: () => { last.current = null; setBack(null); } };
}

/** What is given on a group for all that is in it, in the words of People. */
const given = (all: Shared[]) => listed(all.map((action) => (action === "speak" ? t("manage.given.talk") : action === "view" ? t("manage.given.look") : keepName(action as never))));
/** What follows from a change besides, one sentence for each. `unit` is the group it is in afterwards and `was` the one it leaves. */
function follows({ new_people: news, others_can_join: others, gained, lost, anyone_loses: anyone, listed_people_lose: listed, reminders, home_room: home, room_count: rooms, history_stays: history }: Effects, unit: string, was: string): string[] {
  return [
    history && p("rooms.also.history", { unit: was }), rooms > 0 && pn("rooms.also.rooms", rooms),
    news === null ? p("rooms.also.untold", { unit }) : news > 0 && pn("rooms.also.new", news, { unit }),
    others === null ? p("rooms.also.joinUntold") : others && p("rooms.also.join"), gained.length > 0 && p("rooms.also.gained", { unit, what: given(gained) }), lost.length > 0 && p("rooms.also.lost", { unit: was, what: given(lost) }),
    ...anyone.map((action) => p(`rooms.also.${action}`)), listed > 0 && pn("rooms.also.listed", listed), reminders > 0 && pn("rooms.also.reminders", reminders), home && p("rooms.also.home", { unit: was }),
  ].filter((line) => line !== false);
}

/** Asks whether all that follows is meant too. It is only told by Nora, once the change was asked for. */
export function Besides({ of: { back, busy, leave }, title, go, bad = false, unit, was = unit, to, onGo }: { of: ReturnType<typeof useRegistry>; title: string; go: string; bad?: boolean; unit: Place; was?: Place; /** Where the keyboard goes on once it is done, for what was pressed may be gone by then. */ to?: RefObject<HTMLElement | null>; onGo: () => void }) {
  const meant = useRef(false);
  return (
    <AlertDialog open={!!back} onOpenChange={(open) => { meant.current = false; if (!open) leave(); }}>
      <AlertDialogContent finalFocus={() => (meant.current && to?.current) || true}>
        <AlertDialogHeader><AlertDialogTitle>{title}</AlertDialogTitle><AlertDialogDescription render={<div />}>{back?.anew && <p role="status">{p("rooms.also.anew")}</p>}{back && <ul className="cp-also">{follows(back.effects, nameOf(unit), nameOf(was)).map((line) => <li key={line}>{line}</li>)}</ul>}</AlertDialogDescription></AlertDialogHeader>
        <AlertDialogFooter><AlertDialogCancel>{p("do.leave")}</AlertDialogCancel><AlertDialogAction disabled={busy} variant={bad ? "destructive" : "default"} onClick={() => { meant.current = true; onGo(); }}>{go}</AlertDialogAction></AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
