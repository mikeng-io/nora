from __future__ import annotations

from nora.agent.toolkit.spec import _spec


def build(deps):
    from nora.conversation.adapters.tools.record import _make_transcript_search

    transcript_search = _make_transcript_search(deps)
    from nora.conversation.adapters.tools.record import _make_transcript_read

    transcript_read = _make_transcript_read(deps)
    from nora.conversation.adapters.tools.rooms import _make_room_list

    room_list = _make_room_list(deps)
    from nora.conversation.adapters.tools.query import _make_record_query

    record_query = _make_record_query(deps)
    from nora.conversation.adapters.tools.rooms import _make_poll_list

    poll_list = _make_poll_list(deps)
    from nora.conversation.adapters.tools.rooms import _make_poll_read

    poll_read = _make_poll_read(deps)
    from nora.conversation.adapters.tools.rooms import _make_room_state_read

    room_state_read = _make_room_state_read(deps)
    from nora.conversation.adapters.tools.replies import _make_reply_send

    reply_send = _make_reply_send(deps)
    from nora.conversation.adapters.tools.replies import _make_reaction_send

    reaction_send = _make_reaction_send(deps)
    from nora.conversation.adapters.tools.replies import _make_room_send

    room_send = _make_room_send(deps)
    from nora.conversation.adapters.tools.replies import _make_gif_search

    gif_search = _make_gif_search(deps)
    return (
        _spec("transcript_search", transcript_search),
        _spec("transcript_read", transcript_read),
        _spec("room_list", room_list),
        _spec("record_query", record_query),
        _spec("poll_list", poll_list),
        _spec("poll_read", poll_read),
        _spec("room_state_read", room_state_read),
        _spec("reply_send", reply_send),
        _spec("reaction_send", reaction_send),
        _spec("room_send", room_send),
        _spec("gif_search", gif_search),
    )
