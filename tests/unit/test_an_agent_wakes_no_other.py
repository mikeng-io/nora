"""Two agents in one server and channel: neither opens a turn at the other."""

from types import SimpleNamespace

import pytest

from nora.domain.models import EditTarget
from nora.ingest.policy import CompositePolicy, MentionPolicy, ReplyToNoraPolicy, TriggerTextPolicy
from nora.platform.bridge.rehydrate import (
    message_from_dict,
    message_to_dict,
    observation_from_dict,
    observation_to_dict,
)
from nora.platform.discord.observation_parser import parse_discord_poll_definition
from nora.platform.discord.parser import (
    parse_discord_edit,
    parse_discord_message,
    parse_discord_reaction,
)
from nora.platform.telegram.parser import BotSelf, Captured, parse_update

ONE, TWO = "7100000000000000001", "7100000000000000002"
PERSON = "7100000000000000003"


def _written(author, to, *, bot):
    """What Discord hands every bot of the channel: it names `to`, answers it and says the word."""
    writer = SimpleNamespace(id=int(author), display_name="Someone", bot=bot)
    asked = SimpleNamespace(id=int(to), display_name="Asked", bot=True)
    return SimpleNamespace(
        id=51778682880, author=writer, guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
        content=f"<@{to}> nora, what do you think?", mentions=[asked], attachments=[],
        reference=SimpleNamespace(resolved=SimpleNamespace(
            id=51778682000, author=asked, content="before")),
        stickers=[], embeds=[], mention_everyone=True,
        edited_at=SimpleNamespace(timestamp=lambda: 1.0),
    )


def _gate(own_id):
    own = frozenset({own_id})
    return CompositePolicy((TriggerTextPolicy("nora"), MentionPolicy(own), ReplyToNoraPolicy(own)))


@pytest.mark.parametrize("parse", [parse_discord_message, parse_discord_edit])
@pytest.mark.parametrize(("speaks", "hears"), [(ONE, TWO), (TWO, ONE)])
async def test_neither_answers_the_other_whatever_calls_it(parse, speaks, hears):
    heard = parse(_written(speaks, hears, bot=True), own_id=hears)

    assert heard is not None and heard.body.endswith("what do you think?")  # recorded as any other
    through_the_bridge = message_from_dict(message_to_dict(heard))
    decision = await _gate(hears).should_engage(message=through_the_bridge)
    assert (decision.engage, decision.reason) == (False, "from_bot")


async def test_the_same_words_of_a_person_open_a_turn():
    heard = parse_discord_message(_written(PERSON, TWO, bot=False), own_id=TWO)
    assert heard is not None
    assert (await _gate(TWO).should_engage(message=heard)).engage is True
    assert "by_bot" not in message_to_dict(heard)  # what an earlier release wrote is what it was


def test_another_agent_s_reaction_and_poll_carry_the_mark_over_the_bridge():
    put = parse_discord_reaction(SimpleNamespace(
        guild_id=1, channel_id=2, user_id=int(ONE), message_id=3, emoji="👍",
        member=SimpleNamespace(bot=True)), own_id=TWO, removed=False)
    assert put is not None and put.touch is not None
    assert put.touch.target == EditTarget(message_id="3")
    assert message_from_dict(message_to_dict(put)).by_bot is True

    asked = _written(ONE, TWO, bot=True)
    asked.poll = SimpleNamespace(question="Where?", expires_at=None, answers=[
        SimpleNamespace(id=1, media=SimpleNamespace(text="Here"))])
    poll = parse_discord_poll_definition(asked, own_id=TWO, account_key="made-up")
    assert poll is not None
    assert observation_from_dict(observation_to_dict(poll)).by_bot is True


@pytest.mark.parametrize(("extra", "by_bot"), [
    ({"from": {"id": 9, "is_bot": True, "first_name": "Two"}}, True),
    ({"from": {"id": 9, "is_bot": False, "first_name": "Ash"}}, False),
    # A group that speaks as itself comes with a stand-in that is marked as a bot.
    ({"from": {"id": 1087968824, "is_bot": True, "first_name": "Group"},
      "sender_chat": {"id": -100, "title": "The group"}}, False),
])
def test_telegram_marks_an_account_and_never_its_own_stand_in(extra, by_bot):
    update = {"update_id": 1, "message": {
        "message_id": 5, "date": 1, "chat": {"id": -100, "type": "supergroup"}, "text": "hi",
        **extra}}
    captured = parse_update(update, BotSelf(7, frozenset({"made_up_bot"})))
    assert isinstance(captured, Captured)
    assert captured.message.by_bot is by_bot
