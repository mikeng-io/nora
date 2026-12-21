import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { flushSync } from "react-dom";
import type { ThreadItem } from "../api/pending";
import { Avatars, names } from "../shell/people";
import { clock } from "../time";
import { roomsQuery, threadsQuery, titleName, unitsOf, type Unit } from "./data";
import { holdOrder } from "./heldOrder";
import { ReadNotice } from "./ReadNotice";

export function ThreadsPage({ unit: chosen }: { unit?: string }) {
  const rooms = useQuery(roomsQuery);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const unit = units.find((u) => u.id === chosen) ?? units[0];
  return (
    <div className="in">
      <div className="top">
        <h1>Threads</h1>
        {units.length > 1 && <UnitChoice units={units} current={unit} />}
      </div>
      <ReadNotice error={rooms.error} what="Your rooms" />
      {unit && <UnitThreads key={unit.id} unit={unit} />}
      {rooms.data && units.length === 0 && <p className="soft">You share no rooms with Nora yet.</p>}
    </div>
  );
}

function UnitChoice({ units, current }: { units: Unit[]; current: Unit | undefined }) {
  return (
    <nav className="meta" aria-label="Groups">
      {units.map((u) => (
        <Link key={u.id} to="/" search={{ unit: u.id }} className="tag" aria-current={u.id === current?.id ? "page" : undefined}>
          {u.rooms.join(", ") || "Your own"}
        </Link>
      ))}
    </nav>
  );
}

function UnitThreads({ unit }: { unit: Unit }) {
  const q = useInfiniteQuery(threadsQuery(unit.id));
  const byId = useMemo(() => {
    const m = new Map<string, ThreadItem>();
    for (const page of q.data?.pages ?? []) for (const t of page.payload?.items ?? []) if (!m.has(t.id)) m.set(t.id, t);
    return m;
  }, [q.data]);
  const incoming = useMemo(() => [...byId.keys()], [byId]);
  const [held, setHeld] = useState<string[] | null>(null);
  const { shown, waiting } = holdOrder(held, incoming);
  const shownKey = shown.join("\n");
  useEffect(() => {
    if (q.data && (held === null || held.join("\n") !== shownKey)) setHeld(shownKey ? shownKey.split("\n") : []);
  }, [q.data, held, shownKey]);

  const takeNewOrder = () => {
    const apply = () => flushSync(() => setHeld(incoming));
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      document.startViewTransition(apply);
    } else apply();
  };

  const items = shown.map((id) => byId.get(id)).filter((t): t is ThreadItem => !!t);
  const soonest = items.map((t) => t.next_delivery_at).filter((d): d is string => !!d).sort()[0];

  return (
    <>
      {q.data && (
        <p className="soft swap" key={soonest ?? "none"} style={{ marginTop: -20, marginBottom: 24 }}>
          {soonest ? `Nora acts next: ${clock(soonest)}.` : "Nothing is planned."}
        </p>
      )}
      <ReadNotice error={q.error} what="Threads" shownAt={q.data ? q.dataUpdatedAt : undefined} />
      {waiting && (
        <p className="note" role="status">
          Threads have changed.
          <button className="b" onClick={takeNewOrder}>Show</button>
        </p>
      )}
      {q.data && items.length === 0 && <p className="soft">Nothing is going on that Nora holds open.</p>}
      <ol className="line">
        {items.map((t) => (
          <ThreadRow key={t.id} thread={t} />
        ))}
      </ol>
      {q.hasNextPage && (
        <button className="b" style={{ marginTop: 16 }} onClick={() => q.fetchNextPage()} disabled={q.isFetchingNextPage}>
          More threads
        </button>
      )}
    </>
  );
}

function ThreadRow({ thread: t }: { thread: ThreadItem }) {
  return (
    <li className={`row${t.next_delivery_at ? " will" : ""}`} style={{ viewTransitionName: `row-${titleName(t.id)}` }}>
      <Link className="open" to="/threads/$id" params={{ id: t.id }} viewTransition>
        <h3 style={{ viewTransitionName: titleName(t.id) }}>{t.text ?? "A matter Nora holds"}</h3>
        <span className="next swap" key={t.next_delivery_at ?? "none"}>
          {t.next_delivery_at ? (
            <>
              <span className="will-t">{clock(t.next_delivery_at)}</span> Nora's next step
            </>
          ) : (
            "Nothing planned. Nora keeps it in mind."
          )}
        </span>
        <span className="meta">
          <Avatars people={t.people} />
          <span>{names(t.people)}</span>
          {t.reasoning === "abduced" && <span className="tag">Guess</span>}
        </span>
      </Link>
    </li>
  );
}
