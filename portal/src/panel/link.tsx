import { Link, Navigate, useNavigate, type HistoryState, type NavigateOptions } from "@tanstack/react-router";
import { useCallback, type ComponentProps, type Ref } from "react";
import type { PageName, PanelView } from "./names";

export type PanelTarget =
  | { to: "/panel" }
  | { to: "/panel/$page"; params: { page: string } }
  | { to: "/panel/$page/$item"; params: { page: string; item: string } }
  | { to: "/files/$id"; params: { id: string } };

/** Builds a typed TanStack Router target for a control-panel page, or one item under it. */
export function panelLink(page: PageName | "prices", item?: string): PanelTarget {
  if (item !== undefined) return { to: "/panel/$page/$item", params: { page, item } };
  return page === "overview" ? { to: "/panel" } : { to: "/panel/$page", params: { page } };
}

/** Parses a `/panel/...` or `/files/...` address string into a typed TanStack Router target. */
export function panelTo(address: string): PanelTarget {
  if (address.startsWith("/files/")) return { to: "/files/$id", params: { id: decodeURIComponent(address.slice("/files/".length)) } };
  const parts = address.replace(/^\/panel\/?/, "").split("/").filter(Boolean);
  if (parts.length === 0) return { to: "/panel" };
  if (parts.length === 1) return { to: "/panel/$page", params: { page: decodeURIComponent(parts[0]!) } };
  return { to: "/panel/$page/$item", params: { page: decodeURIComponent(parts[0]!), item: decodeURIComponent(parts[1]!) } };
}

export type PanelSearch = PanelView | true | ((prev: PanelView) => PanelView);
type SharedLinkProps = Omit<ComponentProps<typeof Link>, "to" | "params" | "search" | "state">;
export type PanelLinkProps = SharedLinkProps & {
  /** Either a `/panel/...` address string or a typed `PanelTarget`. */
  to: string | PanelTarget;
  search?: PanelSearch;
  state?: HistoryState | true;
  ref?: Ref<HTMLAnchorElement>;
};

/** A typed router link targeting any control-panel route without casting `to` or `search`. */
export function PanelLink({ to, search, state, ...rest }: PanelLinkProps) {
  const target = typeof to === "string" ? panelTo(to) : to;
  if (target.to === "/files/$id") return <Link to="/files/$id" params={target.params} state={state} {...rest} />;
  if (target.to === "/panel") return <Link to="/panel" search={search} state={state} {...rest} />;
  if (target.to === "/panel/$page") return <Link to="/panel/$page" params={target.params} search={search} state={state} {...rest} />;
  return <Link to="/panel/$page/$item" params={target.params} search={search} state={state} {...rest} />;
}

type SharedNavigateProps = Omit<ComponentProps<typeof Navigate>, "to" | "params" | "search" | "state">;
export type PanelNavigateProps = SharedNavigateProps & {
  to: string | PanelTarget;
  search?: PanelSearch;
  state?: HistoryState | true;
};

/** A typed router redirect targeting any control-panel route. */
export function PanelNavigate({ to, search, state, ...rest }: PanelNavigateProps) {
  const target = typeof to === "string" ? panelTo(to) : to;
  if (target.to === "/files/$id") return <Navigate to="/files/$id" params={target.params} state={state} {...rest} />;
  if (target.to === "/panel") return <Navigate to="/panel" search={search} state={state} {...rest} />;
  if (target.to === "/panel/$page") return <Navigate to="/panel/$page" params={target.params} search={search} state={state} {...rest} />;
  return <Navigate to="/panel/$page/$item" params={target.params} search={search} state={state} {...rest} />;
}

export type PanelNavOptions = {
  search?: PanelSearch;
  state?: HistoryState | true;
  hash?: NavigateOptions["hash"];
  replace?: boolean;
  viewTransition?: NavigateOptions["viewTransition"];
  resetScroll?: boolean;
};

/** Imperative navigation to any control-panel route without casting. */
export function usePanelNavigate() {
  const navigate = useNavigate();
  return useCallback((to: string | PanelTarget, opts: PanelNavOptions = {}) => {
    const target = typeof to === "string" ? panelTo(to) : to;
    if (target.to === "/files/$id") {
      const { search: _, ...rest } = opts;
      return navigate({ to: "/files/$id", params: target.params, ...rest });
    }
    if (target.to === "/panel") return navigate({ to: "/panel", ...opts });
    if (target.to === "/panel/$page") return navigate({ to: "/panel/$page", params: target.params, ...opts });
    return navigate({ to: "/panel/$page/$item", params: target.params, ...opts });
  }, [navigate]);
}
