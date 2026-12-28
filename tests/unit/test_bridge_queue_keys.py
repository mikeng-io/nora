"""Every key a Python bridge or Nora writes in Redis begins with this agent's own prefix."""

from nora.platform.bridge.queue import dedupe_key, src_key, stream_name


def _keys():
    stream = stream_name("discord", "made-up")
    return stream, dedupe_key("v1:event"), src_key(stream, "source")


def test_the_first_agent_s_keys_stay_as_they_were(monkeypatch):
    monkeypatch.delenv("NORA_QUEUE_PREFIX", raising=False)
    assert _keys() == (
        "nq:in:discord:made-up", "nq:dedupe:v1:event", "nq:src:nq:in:discord:made-up:source")


def test_an_added_agent_s_keys_lie_in_its_own_part(monkeypatch):
    monkeypatch.setenv("NORA_QUEUE_PREFIX", "nq-two:")
    assert all(key.startswith("nq-two:") for key in _keys())
