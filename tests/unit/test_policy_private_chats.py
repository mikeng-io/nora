"""A private chat is only ever its person's, so policy.toml may not list one as a room."""

import pytest

from nora.policy import PolicyError, load_policy


def _file(tmp_path, body):
    path = tmp_path / "policy.toml"
    path.write_text(body)
    return path


@pytest.mark.parametrize(("platform", "private"), [
    ("signal", "+85200000001"), ("signal", "a0000000-0000-4000-8000-000000000001"),
    ("whatsapp", "85200000011@s.whatsapp.net"), ("whatsapp", "85200000011:3@s.whatsapp.net"),
    ("signal", "PNI:a0000000-0000-4000-8000-000000000001"), ("signal", " +85200000001 "),
    ("whatsapp", "100000000011@lid"), ("whatsapp", "85200000011@S.WHATSAPP.NET"),
    ("whatsapp", "85200000011@c.us"), ("whatsapp", "85200000011@hosted"),
    ("whatsapp", "100000000011@hosted" + ".lid"), ("whatsapp", "+85200000011"),
    ("telegram", "100000011"), ("telegram", " 100000011 "),
])
@pytest.mark.parametrize("listed", ['id = "{0}"', 'id = "a-room"\nalso_ids = ["{0}"]'])
def test_a_private_chat_is_refused_as_a_room_without_repeating_its_id(
    tmp_path, platform, private, listed,
):
    body = (
        f'default = "deny"\n[[conversations]]\nplatform = "{platform}"\nlabel = "Room"\n'
        'persons = ["miles"]\n'
    )
    with pytest.raises(PolicyError, match="names a private chat") as refused:
        load_policy(_file(tmp_path, body + listed.format(private) + "\n"))
    assert private not in str(refused.value)


@pytest.mark.parametrize(("platform", "room"), [
    ("signal", "a-signal-group"),
    ("whatsapp", "152099000000000000@g.us"), ("telegram", "-1001234567890"),
    ("discord", "100000000000000101/100000000000000102"), ("instagram", "17840000000000001"),
])
def test_a_shared_room_of_every_platform_is_still_listed(tmp_path, platform, room):
    policy = load_policy(_file(tmp_path, (
        f'default = "deny"\n[[conversations]]\nplatform = "{platform}"\nid = "{room}"\n'
        'label = "Room"\npersons = ["miles"]\n'
    )))
    assert policy.conversation(platform, room) is not None


@pytest.mark.parametrize("extra", [
    'id = "+85200000001"\nignore = ["channel"]', 'id = "+85200000001"\nambient = ["channel"]',
    'id = 85200000001', 'id = "a-room"\nalso_ids = "+85200000001"',
])
def test_no_other_refusal_of_an_entry_repeats_a_private_address(tmp_path, extra):
    body = 'default = "deny"\n[[conversations]]\nplatform = "signal"\npersons = ["miles"]\n'
    with pytest.raises(PolicyError) as refused:
        load_policy(_file(tmp_path, body + extra + "\n"))
    assert "85200000001" not in str(refused.value)
