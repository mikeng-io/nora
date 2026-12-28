import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { ChartNoAxesColumn, SlidersHorizontal, UsersRound } from "lucide-react";
import { useEffect, useMemo } from "react";
import type { Place } from "../api/managed";
import { panel } from "../api/panel";
import { Brand } from "../gate/Brand";
import { nameOf } from "../manage/Board";
import { beside, jump, type Item } from "../shell/Jump";
import { platformName } from "../shell/people";
import { useConnections } from "./connected";
import { addressOfWay, MarkOf, nameOfWay, purposeOf } from "./Connections";
import { addressOf, ICONS, usePages } from "./pages";
import { addressOfPrice } from "./Price";
import { addressOfPlace } from "./registry";
import { declared } from "./Setting";
import { ifTheirs } from "./steady";
import { p } from "./words";

/** While the panel is open the one box that goes anywhere goes to its pages, settings, groups, rooms, connections and models before all else. What it names is read once it is opened, and only what is theirs. */
export function Reached() {
  const { pages, places, told } = usePages(), open = jump.use(), navigate = useNavigate(), has = (page: "behaviour" | "connections" | "usage") => !!pages?.includes(page), sets = has("usage");
  const settings = ifTheirs(sets, useQuery({ ...panel.settings, enabled: open && sets })).data?.payload?.items, prices = ifTheirs(sets, useQuery({ ...panel.prices, enabled: open && sets })).data?.payload?.items, { items: ways } = useConnections(told, open && has("connections"));
  const items = useMemo(() => {
    const to = (address: string) => () => void navigate({ to: address as never, viewTransition: true });
    return [
      ...(pages ?? []).map((page): Item => ({ id: `page-${page}`, name: p(`page.${page}`), note: p("panel"), mark: ICONS[page], go: to(addressOf(page)) })),
      ...places.filter((x: Place) => x.kind !== "instance" && !x.removed).map((x): Item => ({ id: x.id, name: nameOf(x), note: x.kind === "unit" ? p("rooms.kind.unit") : p(x.kind === "space" ? "rooms.kind.space" : "rooms.kind.room", { platform: platformName(x.platform ?? "") }), mark: x.kind === "unit" ? <UsersRound className="i" aria-hidden="true" /> : <Brand of={x.platform ?? ""} />, go: to(addressOfPlace(x.id)) })),
      ...ways.map((way): Item => ({ id: `way-${way.id}`, name: nameOfWay(way), note: purposeOf(way), mark: <MarkOf {...way} />, go: to(addressOfWay(way.id)) })),
      ...(settings ?? []).map((of): Item => ({ id: `set-${of.id}`, name: declared(of).name, note: of.id, mark: <SlidersHorizontal className="i" aria-hidden="true" />, go: to(`/panel/behaviour/${of.id}`) })),
      ...(prices ?? []).map((of, _, all): Item => ({ id: `price-${of.id}`, name: of.id, note: p("price.source"), mark: <ChartNoAxesColumn className="i" aria-hidden="true" />, go: to(addressOfPrice(of.id, all.map((x) => x.id))) })),
    ];
  }, [pages, places, ways, settings, prices, navigate]);
  useEffect(() => { beside.set({ label: p("reach.label"), placeholder: p("reach.placeholder"), items }); }, [items]);
  useEffect(() => () => beside.set(null), []);
  return null;
}
