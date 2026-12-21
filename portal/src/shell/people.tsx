import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { locale, t, type MessageKey } from "../i18n";

/** A steady hue for a person, from their id, so they keep one colour everywhere. */
export function hue(id: string): number {
  let h = 0x811c9dc5;
  for (const c of id) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  return h % 360;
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

/** Names as a sentence, the signed-in person as "you": "You, Theo and Mei". */
export function useNames(): (people: Person[]) => string {
  const me = useQuery(q.me).data?.payload?.person.id;
  return (people) => {
    const n = people.map((p) => (p.id === me ? t("people.you") : p.name));
    const sentence = list.format(n);
    return sentence.charAt(0).toUpperCase() + sentence.slice(1);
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
