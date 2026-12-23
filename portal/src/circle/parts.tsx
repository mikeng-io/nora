import { Bookmark, ChevronLeft, Flag, House, PartyPopper, Trophy, Utensils, Wrench, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import type { MapEvent, MapPlace } from "../api/proposed";
import { listed, t, type MessageKey } from "../i18n";
import { useUnits } from "../threads/data";
import { showEveryone } from "./moment";

/** How long a name and a note may be, as Nora takes them. */
export const NAME = 80;
export const NOTE = 300;
/** Words on one line without what nobody sees in them, for Nora takes no name that holds any. */
export const plain = (words: string) => words.replace(/[\p{Cc}\p{Zl}\p{Zp}]/gu, " ").replace(/\p{Cf}/gu, "").trim();
/** Why a place was not saved or changed. */
export const REFUSED = {
  no_such_unit: "place.notInGroup", no_such_place: "place.gone", name_taken: "place.nameTaken", not_yours: "place.notYours", stale_revision: "place.stale",
} satisfies Record<string, MessageKey>;

/** A group in words: it has no name of its own, so it goes by its rooms. */
export const groupOf = (rooms: string[]) => (rooms.length ? t("place.group", { rooms: listed(rooms) }) : t("place.groupUnnamed"));
export function useGroupName(): (unit: string | null) => string {
  const { units } = useUnits();
  return (id) => groupOf(units.find((u) => u.id === id)?.rooms ?? []);
}

const EVENT: Record<MapEvent["use"], LucideIcon> = { food: Utensils, sport: Trophy, repair: Wrench, gathering: PartyPopper };

export function PlaceIcon({ place }: { place: MapPlace }) {
  const Icon = place.kind === "home" ? House : Bookmark;
  return <Icon className="i" aria-hidden="true" />;
}
export function EventIcon({ event }: { event: MapEvent }) {
  const Icon = EVENT[event.use] ?? Flag;
  return <Icon className="i" aria-hidden="true" />;
}

export function PlaceMark({ place }: { place: MapPlace }) {
  return <span className={`pm ${place.kind}`}><PlaceIcon place={place} /></span>;
}

export function EventMark({ event }: { event: MapEvent }) {
  return <span className="pm ev"><EventIcon event={event} /></span>;
}

export function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="blk">
      <h2>{title}</h2>
      {children}
    </section>
  );
}

/** The top of a panel about one person, place or event, with the way back to everyone. */
export function Head({ mark, title, line, side }: { mark: ReactNode; title: string; line: string; side?: string }) {
  return (
    <div className="who">
      <button className="ib" onClick={showEveryone} aria-label={t("circle.everyone")}>
        <ChevronLeft className="i" aria-hidden="true" />
      </button>
      {mark}
      <div>
        <h2 tabIndex={-1}>{title}</h2>
        <div className="small soft swap" key={line}>{line}</div>
        {side && <div className="small soft">{side}</div>}
      </div>
    </div>
  );
}
