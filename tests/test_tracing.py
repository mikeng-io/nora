import json

from nora.obs.metrics import Metrics
from nora.obs.tracing import trace_attributes


def test_trace_attributes_carry_the_provenance_fields(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    doctrine = DoctrineStore(d, canary="C", metrics=Metrics()).get()
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "hi", {})
    attrs = trace_attributes(TagContext("t1", msg, None, (), (), 0.0), doctrine)
    assert attrs["tag_id"] == "t1"
    assert attrs["conversation_id"] == "g1"
    assert attrs["doctrine_sha256"] == doctrine.sha256


def test_trace_attributes_never_carry_message_content(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "a private thing", {})
    attrs = trace_attributes(TagContext("t1", msg, None, (), (), 0.0),
                             DoctrineStore(d, canary="C", metrics=Metrics()).get())
    assert "a private thing" not in json.dumps(attrs)


# `setup_tracing` is not in this module: `nora.obs` may not import `nora.agent` (the
# layered contract), so the provider assembly is
