import { useQuery } from "@tanstack/react-query";
import { useEffect, useId } from "react";
import { q } from "../api/queries";
import { inLanguage, t, type MessageKey } from "../i18n";
import { face, hue, looks, type Look } from "./looks";
import { useMe } from "./session";

export { hue };

/** `name` is null when Nora cannot tell it. */
type Person = { id: string; name: string | null };
export const nameOf = ({ name }: Pick<Person, "name">, inside = false) => name ?? t(inside ? "graph.somebodyInside" : "graph.somebody");

/** Draws everyone as they chose to be drawn. */
export function useLooks() {
  const seen = useQuery(q.people).data?.payload?.items;
  useEffect(() => looks.set(new Map(seen?.flatMap(({ id, look }) => (look ? [[id, look]] : [])))), [seen]);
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

/** A row of faces, four at most with the number of the others, read as one list of names. */
export function Avatars({ people }: { people: Person[] }) {
  const rest = people.slice(4);
  return (
    <span className="avs" {...(people.length > 0 && { role: "img", "aria-label": list().format(people.map((p, i) => nameOf(p, i > 0))) })}>
      {people.slice(0, 4).map((p) => (
        <Avatar key={p.id} person={p} />
      ))}
      {rest.length > 0 && <span className="av av-rest" aria-hidden="true" title={list().format(rest.map((p, i) => nameOf(p, i > 0)))}>+{rest.length}</span>}
    </span>
  );
}

/** Several names in one sentence: "Theo, Mei and Ravi". */
export const list = inLanguage((l) => new Intl.ListFormat(l, { style: "long", type: "conjunction" }));

/** Names in a row, the signed-in person as "you": "You, Theo and Mei", or "you" inside a sentence. */
export function namesOf(people: Pick<Person, "id" | "name">[], me: string | undefined, inside = false): string {
  const n = list().format(people.map((p) => (p.id === me ? t("people.you") : nameOf(p, true))));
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

/** Whether somebody is written with there. An account that only tells where they are is none of a chat. */
export const isChat = (platform: string) => platform !== "portal" && Object.hasOwn(PLATFORMS, platform);

/** A chat platform's name; one this list does not know is shown as it came. */
export function platformName(platform: string): string {
  const key = PLATFORMS[platform];
  return key ? t(key) : platform;
}
