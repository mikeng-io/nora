"""What a wake asks memory with: each talk, picture and post that came in, by its stored vector."""

from datetime import UTC, datetime

from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow

#: Each question is one search by meaning.
MAX_QUESTIONS = 6
_NEVER = datetime.min.replace(tzinfo=UTC)


async def wake_questions(
    read: SqlGraphRead, came_in: tuple[GraphRow, ...],
) -> tuple[tuple[str, ...], frozenset[str], str | None]:
    """The rows that ask, talks before pictures and posts and the newest first; every row that is
    no answer to them; and why something that came in does not ask, if so."""
    messages = [row.graph_id for row in came_in if row.source == "messages"]
    seen = [row for row in came_in if row.source in ("media_item", "social_item")]
    natives = tuple(dict.fromkeys(
        native for row in seen if isinstance(native := (row.image or {}).get("message_id"), int)))
    carriers = [key.graph_id for key in (await read.message_keys(natives)).values]
    stands_in = await exchange_rows(read, tuple(dict.fromkeys((*messages, *carriers))))
    talks = {row.graph_id: row for key in messages if (row := stands_in.get(key)) is not None}
    asking = [row.graph_id for rows in (talks.values(), seen)
              for row in sorted(rows, key=lambda row: row.event_time or _NEVER, reverse=True)]
    own = frozenset((*(row.graph_id for row in came_in), *carriers,
                     *(row.graph_id for row in stands_in.values())))
    cause = ("questions_bound" if len(asking) > MAX_QUESTIONS else
             "question_unread" if any(key not in stands_in for key in messages) else None)
    return tuple(asking[:MAX_QUESTIONS]), own, cause
