"""Resolve case senders through the deployment's production identity roster."""

from collections.abc import Callable
from pathlib import Path

from nora import memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.models import PersonRef
from nora.domain.ports import ChannelDirectory
from nora.persons import Persons, PersonsError, load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy, PolicyError, load_policy
from nora.subject.bridge_stubs import discord_channels


def case_sender_resolver(path: Path) -> Callable[[str, str], PersonRef]:
    """Load identities once and resolve a sender on the case's platform."""
    persons = _load_roster(path)

    def resolve(platform: str, sender: str) -> PersonRef:
        if person := persons.resolve(platform, sender):
            return person
        person_id = persons.subject_id_for(sender)
        if person_id in persons.by_person and persons.platform_ids(platform, person_id):
            return persons.by_person[person_id]
        raise ValueError("unknown case sender pseudonym on the anchor platform")

    return resolve


def case_rooms(path: Path, policy_path: Path) -> memory.wire.RetrievalAccess:
    """Map the deployment's rooms as the run's wake poller does, its direct rooms apart.

    A server entry's channels come from the private snapshot the run reads.
    """
    channels = StaticChannelDirectory(channels=discord_channels())
    persons, policy = _load_roster(path), _load_rooms(policy_path, channels)
    access = IdentityAccess.for_files(persons, policy)
    return memory.wire.RetrievalAccess(access, LineagePolicy.from_policy(policy, access=access))


def case_room_member(path: Path, policy_path: Path) -> Callable[[str, str], PersonRef]:
    """Select a listed room member who has an account on the anchor platform."""
    persons, policy = _load_roster(path), _load_rooms(policy_path)

    def member(platform: str, conversation_id: str) -> PersonRef:
        conversation = policy.conversation(platform, conversation_id)
        if conversation is not None:
            for person in persons.room_members(conversation.persons):
                if persons.platform_ids(platform, person.person_id):
                    return person
        raise ValueError("case has no known default room member")

    return member


def _load_rooms(path: Path, channels: ChannelDirectory | None = None) -> Policy:
    try:
        return load_policy(path, channels=channels)
    except PolicyError:
        raise ValueError("case policy is malformed or unavailable") from None


def _load_roster(path: Path) -> Persons:
    try:
        return load_persons(path)
    except PersonsError:
        raise ValueError("case identity is malformed or unavailable") from None
