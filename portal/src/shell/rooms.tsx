// How a room is called, the same on every page (docs/design/identity/resources.md).
import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { parts, t } from "../i18n";
import { platformName } from "./people";

/** `name` is null when Nora cannot tell it, and `server` is there for a room of a Discord server. */
export type Room = { name?: string | null; server?: string | null };

/** A room in words: by its own name, and one of a server with that, for many of them have a "#general". */
export function calledRoom({ name, server }: Room, inside = false): string {
  const own = name ?? t(inside ? "room.unnamedInside" : "room.unnamed");
  return server ? t("room.inServer", { room: own, server }) : own;
}

/** Names a room that a row came with, whose server only the list of rooms tells. */
export function useRoomName(): (room: { id: string; name: string | null }, inside?: boolean) => string {
  const all = useQuery(q.rooms).data?.payload?.items;
  return ({ id, name }, inside) => calledRoom({ name, server: all?.find((r) => r.id === id)?.server ?? null }, inside);
}

/** What stands under a room's name: its server, and the platform it is on. */
export const roomNote = ({ platform, server }: Room & { platform: string }) => parts([server, platformName(platform)]);

/** A room in a list: its platform's mark, its name, and its server. */
export function RoomLine({ room }: { room: Room & { platform: string } }) {
  return (
    <>
      <span className="tile"><Brand of={room.platform} /></span>
      <div><b>{room.name ?? t("room.unnamed")}</b><div className="small soft">{roomNote(room)}</div></div>
    </>
  );
}
