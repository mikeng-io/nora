import { useNavigate } from "@tanstack/react-router";
import { Menu } from "glisse";
import { AppWindow, FileText, Music2, Settings, SlidersHorizontal, UserRound, UsersRound } from "lucide-react";
import type { ReactNode, TouchEvent } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { useApps } from "../apps/apps";
import { Wrote } from "../conversation/Wrote";
import { talk } from "../conversation/state";
import { parts, t, type MessageKey } from "../i18n";
import { SoundMark } from "../music/Sounding";
import { Lamp } from "../status/Lamp";
import { Arches, Reaching, Spool, Strands } from "./icons";

type Own = { to: "/" | "/circle" | "/graph" | "/music" | "/documents" | "/you" | "/manage" | "/status"; label: MessageKey; icon: ReactNode; under: string[] };
/** `at` is its address, which no other place has. */
type Place = { at: string; way: { to: Own["to"] } | { to: "/apps/$id"; params: { id: string } }; name: string; icon: ReactNode; under: string[] };

const icon = (I: typeof UsersRound) => <I className="i" aria-hidden="true" />;
const PLACES: Own[] = [
  { to: "/", label: "nav.threads", icon: <Spool />, under: ["/threads/"] },
  { to: "/circle", label: "nav.circle", icon: icon(UsersRound), under: ["/people/", "/rooms/", "/pictures"] },
  { to: "/graph", label: "nav.graph", icon: <Arches />, under: [] },
  { to: "/music", label: "nav.music", icon: icon(Music2), under: [] },
  { to: "/documents", label: "nav.documents", icon: icon(FileText), under: ["/documents/", "/artifacts/"] },
  { to: "/you", label: "nav.you", icon: icon(UserRound), under: [] },
  { to: "/manage", label: "nav.manage", icon: icon(SlidersHorizontal), under: [] },
  { to: "/status", label: "nav.status", icon: <Reaching />, under: [] },
];

/** Every app has this one, for the portal knows none of them. */
export const appIcon = icon(AppWindow);

/** The places that are there for this person here: Manage where they may look after something, and each app that the installation names, by the name it gives. */
export function usePlaces(manages: boolean): Place[] {
  const apps = useApps().map(({ id, name }): Place => ({ at: `/apps/${id}`, way: { to: "/apps/$id", params: { id } }, name, icon: appIcon, under: [] }));
  return PLACES.filter((p) => p.to !== "/manage" || manages).flatMap(({ to, label, ...p }) => [{ ...p, at: to, way: { to }, name: t(label) }, ...(to === "/music" ? apps : [])]);
}

/** Whether a page is this place or one of those under it. */
export const isAt = (p: Place, path: string) => path === p.at || p.under.some((u) => path.startsWith(u));

/** The menu acts as the finger lifts and is gone; the browser's own click would then press whatever lay under it. */
export const onlyOnce = (e: TouchEvent) => { if ((e.target as Element).closest(".lg-menu-item")) e.preventDefault(); };

/** On a phone the places are behind one round button at the thumb. Nora is nearest to it, and opens over whatever is there. */
export function Places({ path, manages }: { path: string; manages: boolean }) {
  const navigate = useNavigate(), wrote = talk.wrote.use();
  const places = usePlaces(manages);
  // The library's rows take no state of their own, so which one is open is also said in words.
  const named = (name: string, here: boolean, at?: string) => <span aria-current={here ? "page" : undefined}>{name}{at === "/status" && <Lamp />}{at === "/music" && <SoundMark />}{here && <span className="sr"> {t("nav.here")}</span>}</span>;
  return (
    <div onTouchEnd={onlyOnce}>
      <Menu
        aria-label={parts([t("nav.label"), wrote && t("talk.wrote")])} icon={<><Strands /><Wrote /></>}
        items={[
          ...places.map((p) => ({ label: named(p.name, isAt(p, path), p.at), icon: p.icon, onSelect: () => void navigate({ ...p.way, viewTransition: true }) })),
          { label: named(t("nav.settings"), path === "/settings"), icon: icon(Settings), onSelect: () => void navigate({ to: "/settings", viewTransition: true }) },
          "separator" as const,
          { label: <span>Nora<Wrote /></span>, icon: <img src={emblem} alt="" />, onSelect: () => talk.open.set(true) },
        ]}
      />
    </div>
  );
}
