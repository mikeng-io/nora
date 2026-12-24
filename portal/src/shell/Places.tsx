import { useNavigate } from "@tanstack/react-router";
import { Menu } from "glisse";
import { FileText, Gamepad2, Music2, Settings, SlidersHorizontal, UserRound, UsersRound } from "lucide-react";
import type { ReactNode, TouchEvent } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { Wrote } from "../conversation/Wrote";
import { talk } from "../conversation/state";
import { useApps } from "../game/apps";
import { parts, t, type MessageKey } from "../i18n";
import { SoundMark } from "../music/Sounding";
import { Lamp } from "../status/Lamp";
import { Arches, Reaching, Spool, Strands } from "./icons";

type Place = { to: "/" | "/circle" | "/graph" | "/music" | "/game" | "/documents" | "/you" | "/manage" | "/status"; label: MessageKey; icon: ReactNode; under: string[] };

const icon = (I: typeof UsersRound) => <I className="i" aria-hidden="true" />;
const PLACES: Place[] = [
  { to: "/", label: "nav.threads", icon: <Spool />, under: ["/threads/"] },
  { to: "/circle", label: "nav.circle", icon: icon(UsersRound), under: ["/people/", "/rooms/", "/pictures"] },
  { to: "/graph", label: "nav.graph", icon: <Arches />, under: [] },
  { to: "/music", label: "nav.music", icon: icon(Music2), under: [] },
  { to: "/game", label: "nav.game", icon: icon(Gamepad2), under: [] },
  { to: "/documents", label: "nav.documents", icon: icon(FileText), under: ["/documents/", "/artifacts/"] },
  { to: "/you", label: "nav.you", icon: icon(UserRound), under: [] },
  { to: "/manage", label: "nav.manage", icon: icon(SlidersHorizontal), under: [] },
  { to: "/status", label: "nav.status", icon: <Reaching />, under: [] },
];

/** The places that are there for this person here: Manage where they may look after something, Game where the installation names an app. */
export function usePlaces(manages: boolean): Place[] {
  const plays = useApps().length > 0;
  return PLACES.filter((p) => (p.to !== "/manage" || manages) && (p.to !== "/game" || plays));
}

/** Whether a page is this place or one of those under it. */
export const isAt = (p: Place, path: string) => path === p.to || p.under.some((u) => path.startsWith(u));

/** The menu acts as the finger lifts and is gone; the browser's own click would then press whatever lay under it. */
export const onlyOnce = (e: TouchEvent) => { if ((e.target as Element).closest(".lg-menu-item")) e.preventDefault(); };

/** On a phone the places are behind one round button at the thumb. Nora is nearest to it, and opens over whatever is there. */
export function Places({ path, manages }: { path: string; manages: boolean }) {
  const navigate = useNavigate(), wrote = talk.wrote.use();
  const places = usePlaces(manages);
  // The library's rows take no state of their own, so which one is open is also said in words.
  const named = (label: MessageKey, here: boolean) => <span aria-current={here ? "page" : undefined}>{t(label)}{label === "nav.status" && <Lamp />}{label === "nav.music" && <SoundMark />}{here && <span className="sr"> {t("nav.here")}</span>}</span>;
  return (
    <div onTouchEnd={onlyOnce}>
      <Menu
        aria-label={parts([t("nav.label"), wrote && t("talk.wrote")])} icon={<><Strands /><Wrote /></>}
        items={[
          ...places.map((p) => ({ label: named(p.label, isAt(p, path)), icon: p.icon, onSelect: () => void navigate({ to: p.to, viewTransition: true }) })),
          { label: named("nav.settings", path === "/settings"), icon: icon(Settings), onSelect: () => void navigate({ to: "/settings", viewTransition: true }) },
          "separator" as const,
          { label: <span>Nora<Wrote /></span>, icon: <img src={emblem} alt="" />, onSelect: () => talk.open.set(true) },
        ]}
      />
    </div>
  );
}
