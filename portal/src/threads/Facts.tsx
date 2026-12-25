// What is told of a thread beside its words, the same way in the list and on its own page: who, in which room, how old and what is new.
import { useQuery } from "@tanstack/react-query";
import { createContext } from "react";
import type { Schemas, ThreadItem } from "../api/client";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { age } from "../time";

/** What on the page is pointed at, by the id of its row, so that whatever else tells of the same row answers. */
export const Lit = createContext<{ id: string | null; light: (id: string | null) => void }>({ id: null, light: () => {} });

/** A room by its platform's mark and its name. */
export function Where({ room }: { room: Schemas["RoomRef"] }) {
  const roomName = useRoomName();
  const platform = useQuery(q.rooms).data?.payload?.items.find((r) => r.id === room.id)?.platform;
  return <span className="in-room" title={roomName(room)}>{platform && <Brand of={platform} />}<span>{roomName(room)}</span></span>;
}

/** Names on one line: three of them, or two and how many more there are. */
export function useFewNames() {
  const names = useNames();
  return (people: Schemas["PersonRef"][]) => (people.length > 3 ? tn("thread.andOthers", people.length - 2, { names: names(people.slice(0, 1)), other: names(people.slice(1, 2), true) }) : names(people));
}

/** How old what Nora says of it is, and how much was said since. */
export const aged = ({ asserted_at, items_since }: Pick<ThreadItem, "asserted_at" | "items_since">) => [asserted_at && t("thread.asOf", { age: age(asserted_at) }), !!items_since && tn("thread.newSince", items_since)].filter(Boolean).join(t("join.list"));
