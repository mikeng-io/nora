from __future__ import annotations

from nora.agent.toolkit.spec import _spec


def build(deps):
    from nora.conversation.adapters.tools.record import _make_transcript_search

    transcript_search = _make_transcript_search(deps)
    from nora.conversation.adapters.tools.record import _make_transcript_read

    transcript_read = _make_transcript_read(deps)
    from nora.conversation.adapters.tools.rooms import _make_room_list

    room_list = _make_room_list(deps)
    from nora.conversation.adapters.tools.rooms import _make_poll_list

    poll_list = _make_poll_list(deps)
    from nora.conversation.adapters.tools.rooms import _make_poll_read

    poll_read = _make_poll_read(deps)
    from nora.conversation.adapters.tools.polls import _make_poll_create, _make_poll_vote

    poll_create = _make_poll_create(deps)
    poll_vote = _make_poll_vote(deps)
    from nora.conversation.adapters.tools.rooms import _make_observation_query

    observation_query = _make_observation_query(deps)
    from nora.conversation.adapters.tools.replies import _make_message_send

    message_send = _make_message_send(deps)
    from nora.conversation.adapters.tools.drafts import _make_draft_create

    draft_create = _make_draft_create(deps)
    from nora.conversation.adapters.tools.replies import _make_gif_search

    gif_search = _make_gif_search(deps)
    return (
        _spec("transcript_search", transcript_search),
        _spec("transcript_read", transcript_read),
        _spec("room_list", room_list),
        _spec("poll_list", poll_list),
        _spec("poll_read", poll_read),
        _spec("poll_create", poll_create),
        _spec("poll_vote", poll_vote),
        _spec("observation_query", observation_query),
        _spec("message_send", message_send),
        _spec("gif_search", gif_search),
        _spec("draft_create", draft_create),
    )
