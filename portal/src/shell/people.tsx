import { useQuery } from "@tanstack/react-query";
import { useEffect, useId } from "react";
import type { Look } from "../api/proposed";
import { q } from "../api/queries";
import { inLanguage, t, type MessageKey } from "../i18n";
import { face, hue, looks } from "./looks";
import { useMe } from "./session";

export { hue };

/** `name` is null when Nora cannot tell it. */
type Person = { id: string; name: string | null };
export const nameOf = ({ name }: Pick<Person, "name">) => name ?? t("manage.unnamed");

/** Draws everyone as they chose to be drawn. */
export function useLooks() {
  const chosen = useQuery(q.looks).data?.payload;
  useEffect(() => looks.set(new Map(chosen?.map((c) => [c.person, c.look]))), [chosen]);
}

/** A person's picture, beside their name unless it is `alone`. `look` shows them as they would be, before they have chosen it. */
export function Avatar({ person, large = false, alone = false, look }: { person: Person; large?: boolean; alone?: boolean; look?: Look }) {
  const chosen = looks.use().get(person.id);
  const uid = useId();
  const shown = look ?? chosen;
  return (
    <span
      className={large ? "av lg" : "av"} style={{ "--h": shown?.hue ?? hue(person.id) } as React.CSSProperties} title={nameOf(person)}
      {...(alone ? { role: "img", "aria-label": nameOf(person) } : { "aria-hidden": true })}
      dangerouslySetInnerHTML={{ __html: face(person.id, shown, uid) }}
    />
  );
}

export function Avatars({ people }: { people: Person[] }) {
  return (
    <span className="avs">
      {people.map((p) => (
        <Avatar key={p.id} person={p} alone />
      ))}
    </span>
  );
}

/** Several names in one sentence: "Theo, Mei and Ravi". */
export const list = inLanguage((l) => new Intl.ListFormat(l, { style: "long", type: "conjunction" }));

/** Names in a row, the signed-in person as "you": "You, Theo and Mei", or "you" inside a sentence. */
export function namesOf(people: Pick<Person, "id" | "name">[], me: string | undefined, inside = false): string {
  const n = list().format(people.map((p) => (p.id === me ? t("people.you") : nameOf(p))));
  return inside ? n : n.charAt(0).toUpperCase() + n.slice(1);
}
export function useNames(): (people: Pick<Person, "id" | "name">[], inside?: boolean) => string {
  const me = useMe()?.person.id;
  return (people, inside) => namesOf(people, me, inside);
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
