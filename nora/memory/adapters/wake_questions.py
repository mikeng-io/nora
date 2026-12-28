"""What a wake asks memory with: each talk, picture and post that came in, by its stored vector."""

from datetime import UTC, datetime

from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import WakeQuestions

#: Each question is one search by meaning.
MAX_QUESTIONS = 6
_NEVER = datetime.min.replace(tzinfo=UTC)


async def wake_questions(read: SqlGraphRead, came_in: tuple[GraphRow, ...]) -> WakeQuestions:
    """Talks ask before pictures and posts, and the newest first."""
    messages = [row.graph_id for row in came_in if row.source == "messages"]
    seen = [row for row in came_in if row.source in ("media_item", "social_item")]
    natives = tuple(dict.fromkeys(
        native for row in seen if isinstance(native := (row.image or {}).get("message_id"), int)))
    carried = await read.message_keys(natives)
    if carried.status != "ok":
        # The talk a picture was sent in is unknown, and would come back as its own answer.
        seen = [row for row in seen if row.source != "media_item"]
    carriers = [key.graph_id for key in carried.values]
    stands_in = await exchange_rows(read, tuple(dict.fromkeys((*messages, *carriers))))
    talks = {row.graph_id: row for key in messages if (row := stands_in.get(key)) is not None}
    asking = [row.graph_id for rows in (talks.values(), seen)
              for row in sorted(rows, key=lambda row: row.event_time or _NEVER, reverse=True)]
    unread = carried.status != "ok" or any(key not in stands_in for key in messages)
    return WakeQuestions(
        tuple(asking[:MAX_QUESTIONS]),
        frozenset((*(row.graph_id for row in came_in), *carriers,
                   *(row.graph_id for row in stands_in.values()))),
        "questions_bound" if len(asking) > MAX_QUESTIONS else "question_unread" if unread else None)
