import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft } from "lucide-react";
import type { ThreadClosed, ThreadDeed, ThreadDetail, ThreadRow } from "../api/pending";
import { Avatars, names } from "../shell/people";
import { age, clock } from "../time";
import { listedThread, threadQuery, titleName } from "./data";
import { ReadNotice } from "./ReadNotice";

export function ThreadPage({ id }: { id: string }) {
  const client = useQueryClient();
  const q = useQuery(threadQuery(id));
  const detail = q.data?.payload ?? undefined;
  const head = detail ?? listedThread(client, id);
  const missing = q.data?.outcome === "nothing_found";

  return (
    <div className="in">
      <Link to="/" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        Threads
      </Link>
      {missing ? (
        <p className="soft">This thread is not there for you. It may have been revised from something you can't see.</p>
      ) : (
        <>
          <h1 style={{ viewTransitionName: titleName(id) }}>{head?.text ?? "A matter Nora holds"}</h1>
          {head && (
            <div className="meta" style={{ marginTop: 12 }}>
              <Avatars people={head.people} />
              <span>{names(head.people)}</span>
              {head.state === "settled" && <span className="tag">Settled</span>}
              {head.reasoning === "abduced" && <span className="tag">Guess</span>}
            </div>
          )}
          <ReadNotice error={q.error} what="This thread" shownAt={q.data ? q.dataUpdatedAt : undefined} />
          {detail && <Sections thread={detail} />}
        </>
      )}
    </div>
  );
}

function Sections({ thread }: { thread: ThreadDetail }) {
  return (
    <div className="swap">
      {thread.rests_on.length > 0 && (
        <>
          <h2 className="sec">What it rests on</h2>
          <ol className="line">
            {thread.rests_on.map((r, i) => (
              <Rests key={i} row={r} />
            ))}
          </ol>
        </>
      )}
      <h2 className="sec">What Nora does next</h2>
      <ol className="line">
        {thread.next.length === 0 && (
          <li style={{ "--k": "14px" } as React.CSSProperties}>
            <div className="ev soft">Nothing planned.</div>
          </li>
        )}
        {thread.next.map((n, i) => (
          <li key={i} className={n.next_delivery_at ? "will" : ""} style={{ "--k": "14px" } as React.CSSProperties}>
            <div className="ev">
              {n.next_delivery_at && <span className="will-t">{clock(n.next_delivery_at)}</span>}
              <div>{n.text ?? "A step Nora holds"}</div>
            </div>
          </li>
        ))}
      </ol>
      {thread.happened.length > 0 && (
        <>
          <h2 className="sec">What happened</h2>
          <ol className="line">
            {thread.happened.map((h, i) => (
              <Happened key={i} event={h} />
            ))}
          </ol>
        </>
      )}
    </div>
  );
}

function Rests({ row }: { row: ThreadRow }) {
  const guess = row.part === "guess" || row.reasoning === "abduced";
  const since = row.items_since ? `, ${row.items_since} new since` : "";
  return (
    <li style={{ "--k": "14px" } as React.CSSProperties}>
      <div className="ev">
        <div className={row.state === "retired" ? "gone" : undefined}>
          {guess && <span className="tag">Guess</span>} {row.state === "disputed" && <span className="tag">Disputed</span>} {row.text}
        </div>
        <div className="small soft">
          {[row.by?.name, row.at && (guess ? age(row.at) : clock(row.at))].filter(Boolean).join(", ")}
          {since}
        </div>
      </div>
    </li>
  );
}

function Happened({ event }: { event: ThreadClosed | ThreadDeed }) {
  const when = event.kind === "deed" ? event.at : event.ended_at;
  const how = event.kind === "deed" ? event.outcome : event.ending;
  return (
    <li style={{ "--k": "14px" } as React.CSSProperties}>
      <div className="ev">
        <div>{event.text ?? "A step Nora took"}</div>
        <div className="small soft">
          {[how, when && clock(when), event.kind === "deed" && event.incomplete ? "account incomplete" : null]
            .filter(Boolean)
            .join(", ")}
        </div>
      </div>
    </li>
  );
}
