import { Link, Outlet, useRouterState } from "@tanstack/react-router";
import { SlidersHorizontal, UserRound, UsersRound } from "lucide-react";
import type { ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { Spool } from "./icons";

type Place = { to: "/" | "/circle" | "/you" | "/manage"; label: string; icon: ReactNode; under?: string };

const PLACES: Place[] = [
  { to: "/", label: "Threads", icon: <Spool />, under: "/threads/" },
  { to: "/circle", label: "Circle", icon: <UsersRound className="i" aria-hidden="true" /> },
  { to: "/you", label: "You", icon: <UserRound className="i" aria-hidden="true" /> },
  { to: "/manage", label: "Manage", icon: <SlidersHorizontal className="i" aria-hidden="true" /> },
];

export function Frame() {
  const path = useRouterState({ select: (s) => s.location.pathname });
  return (
    <div className="frame">
      <nav className="rail" aria-label="Places">
        <div className="mark">
          <img src={emblem} alt="" />
          <span>NORA</span>
        </div>
        {PLACES.map((p) => {
          const here = path === p.to || (!!p.under && path.startsWith(p.under));
          return (
            <Link key={p.to} to={p.to} className="nav" aria-current={here ? "page" : undefined} viewTransition>
              {p.icon}
              <span className="l">{p.label}</span>
            </Link>
          );
        })}
      </nav>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}

export function NotBuilt({ title }: { title: string }) {
  return (
    <div className="in">
      <div className="top">
        <h1>{title}</h1>
        <p className="soft">Not built yet.</p>
      </div>
    </div>
  );
}
