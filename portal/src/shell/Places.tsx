import { useNavigate, useRouter } from "@tanstack/react-router";
import { Menu } from "glisse";
import { ArrowUpRight, FileText, Gamepad2, Music2, Settings, SlidersHorizontal, UserRound, UsersRound } from "lucide-react";
import { useRef, type ReactNode, type TouchEvent } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { Wrote } from "../conversation/Wrote";
import { talk } from "../conversation/state";
import { useApps } from "../apps/apps";
import { parts, t, type MessageKey } from "../i18n";
import { SoundMark } from "../music/Sounding";
import { Lamp } from "../status/Lamp";
import { Arches, Reaching, Spool, Strands } from "./icons";

type Place = { to: "/" | "/circle" | "/graph" | "/music" | "/documents" | "/you" | "/manage" | "/status"; label: MessageKey; icon: ReactNode; under: string[] };

const icon = (I: typeof UsersRound) => <I className="i" aria-hidden="true" />;
const PLACES: Place[] = [
  { to: "/", label: "nav.threads", icon: <Spool />, under: ["/threads/"] },
  { to: "/circle", label: "nav.circle", icon: icon(UsersRound), under: ["/people/", "/rooms/", "/pictures"] },
  { to: "/graph", label: "nav.graph", icon: <Arches />, under: [] },
  { to: "/music", label: "nav.music", icon: icon(Music2), under: [] },
  { to: "/documents", label: "nav.documents", icon: icon(FileText), under: ["/documents/", "/artifacts/"] },
  { to: "/you", label: "nav.you", icon: icon(UserRound), under: [] },
  { to: "/manage", label: "nav.manage", icon: icon(SlidersHorizontal), under: [] },
  { to: "/status", label: "nav.status", icon: <Reaching />, under: [] },
];

/** The places that are there for this person here: Manage only where they may look after something. */
export function usePlaces(manages: boolean): Place[] {
  return PLACES.filter((p) => p.to !== "/manage" || manages);
}

/** After this place the menu names the apps. */
export const APPS_AFTER = "/music";
export const appIcon = icon(Gamepad2);
/** An app is a site of its own, so it has a tab of its own and the portal stays where it is. */
export const openApp = (url: string) => void window.open(url, "_blank", "noopener");
/** An app's name in the menu, and that it opens beside the portal. */
export const AppName = ({ name }: { name: string }) => <>{name}<ArrowUpRight className="i out" aria-hidden="true" /><span className="sr"> {t("nav.newTab")}</span></>;

/** Whether a page is this place or one of those under it. */
export const isAt = (p: Place, path: string) => path === p.to || p.under.some((u) => path.startsWith(u));

/** The menu acts as the finger lifts and is gone; the browser's own click would then press whatever lay under it. */
export const onlyOnce = (e: TouchEvent) => { if ((e.target as Element).closest(".lg-menu-item")) e.preventDefault(); };

/** Once the menu is out of sight, or is opened anew, or is gone with a phone that was turned. A page that is drawn while the menu still moves holds it still halfway. */
function closed(menu: HTMLElement, then: () => void) {
  requestAnimationFrame(() => {
    const leaving = menu.isConnected && menu.querySelector(".lg-menu-card[data-phase=leaving]");
    // The library keeps it for a while after it has faded.
    if (leaving && getComputedStyle(leaving).opacity !== "0") closed(menu, then); else then();
  });
}

/** On a phone the places are behind one round button at the thumb. Nora is nearest to it, and opens over whatever is there. */
export function Places({ path, manages }: { path: string; manages: boolean }) {
  const navigate = useNavigate(), router = useRouter(), wrote = talk.wrote.use(), menu = useRef<HTMLDivElement>(null);
  // What the page needs is asked for as the menu closes, so the wait for the one is spent on the other.
  const go = (to: Place["to"] | "/settings") => {
    const step = () => router.history.location.state.__TSR_index, from = step();
    void router.preloadRoute({ to });
    // Whoever went elsewhere meanwhile, as with Back, stays there. A page that only puts its own address right is no such step.
    closed(menu.current!, () => { if (step() === from) void navigate({ to, viewTransition: { types: ["menu"] } }); });
  };
  const places = usePlaces(manages), apps = useApps().map(({ name, url }) => ({ label: <span><AppName name={name} /></span>, icon: appIcon, onSelect: (): void => openApp(url) }));
  // The library's rows take no state of their own, so which one is open is also said in words.
  const named = (label: MessageKey, here: boolean) => <span aria-current={here ? "page" : undefined}>{t(label)}{label === "nav.status" && <Lamp />}{label === "nav.music" && <SoundMark />}{here && <span className="sr"> {t("nav.here")}</span>}</span>;
  return (
    <div ref={menu} onTouchEnd={onlyOnce}>
      <Menu
        aria-label={parts([t("nav.label"), wrote && t("talk.wrote")])} icon={<><Strands /><Wrote /></>}
        items={[
          ...places.flatMap((p) => [{ label: named(p.label, isAt(p, path)), icon: p.icon, onSelect: (): void => go(p.to) }, ...(p.to === APPS_AFTER ? apps : [])]),
          { label: named("nav.settings", path === "/settings"), icon: icon(Settings), onSelect: () => go("/settings") },
          "separator" as const,
          { label: <span>Nora<Wrote /></span>, icon: <img src={emblem} alt="" />, onSelect: () => talk.open.set(true) },
        ]}
      />
    </div>
  );
}
