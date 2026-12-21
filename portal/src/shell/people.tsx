import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { locale, t, type MessageKey } from "../i18n";

/**
 * A steady hue for a person, from their id: one of ten, a clear step apart from each other
 * and from copper, petal and the state colours, so a person keeps one colour everywhere.
 */
export function hue(id: string): number {
  let h = 0x811c9dc5;
  for (const c of id) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  h = Math.imul(h ^ (h >>> 16), 0x85ebca6b) >>> 0;
  h = Math.imul(h ^ (h >>> 13), 0xc2b2ae35) >>> 0;
  const step = ((h ^ (h >>> 16)) >>> 0) % 10;
  return step < 3 ? 78 + step * 23.5 : 134 + step * 23.5;
}

type Person = { id: string; name: string };

export function Avatar({ person, large = false }: { person: Person; large?: boolean }) {
  return (
    <span className={large ? "av lg" : "av"} style={{ "--h": hue(person.id) } as React.CSSProperties} title={person.name}>
      {person.name.slice(0, 1).toUpperCase()}
    </span>
  );
}

export function Avatars({ people }: { people: Person[] }) {
  return (
    <span className="avs">
      {people.map((p) => (
        <Avatar key={p.id} person={p} />
      ))}
    </span>
  );
}

const list = new Intl.ListFormat(locale, { style: "long", type: "conjunction" });

/** Names in a row, the signed-in person as "you": "You, Theo and Mei", or "you" inside a sentence. */
export function useNames(): (people: Person[], inside?: boolean) => string {
  const me = useQuery(q.me).data?.payload?.person.id;
  return (people, inside = false) => {
    const n = list.format(people.map((p) => (p.id === me ? t("people.you") : p.name)));
    return inside ? n : n.charAt(0).toUpperCase() + n.slice(1);
  };
}

const PLATFORMS: Record<string, MessageKey> = {
  signal: "platform.signal", whatsapp: "platform.whatsapp", discord: "platform.discord",
  telegram: "platform.telegram", instagram: "platform.instagram", portal: "platform.portal",
};

/** A chat platform's name; one this list does not know is shown as it came. */
export function platformName(platform: string): string {
  const key = PLATFORMS[platform];
  return key ? t(key) : platform;
}
