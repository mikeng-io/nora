import { Bookmark, BriefcaseBusiness, CalendarDays, ChevronLeft, Coffee, House, MapPin, Mountain, Trophy, Utensils, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import type { MapPlace } from "../api/proposed";
import { t } from "../i18n";
import { showEveryone } from "./moment";

/** How long a name and a note may be, as Nora takes them. */
export const NAME = 80;
export const NOTE = 300;

const PLACE: Record<NonNullable<MapPlace["use"]>, LucideIcon> = { food: Utensils, coffee: Coffee, sport: Trophy, work: BriefcaseBusiness, outdoors: Mountain };

/** A home is a house whatever it is used for; any other place shows what people go there for. */
export function PlaceIcon({ place }: { place: MapPlace }) {
  const Icon = place.kind === "home" ? House : place.use ? PLACE[place.use] : place.kind === "saved" ? Bookmark : MapPin;
  return <Icon className="i" aria-hidden="true" />;
}
export const EventIcon = () => <CalendarDays className="i" aria-hidden="true" />;

export function PlaceMark({ place }: { place: MapPlace }) {
  return <span className={`pm ${place.kind}`}><PlaceIcon place={place} /></span>;
}

export const EventMark = () => <span className="pm ev"><EventIcon /></span>;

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
