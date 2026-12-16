"""A deployment file read binds the current deployment, not an earlier one."""

import pytest
from strands_evals import Case

from evals import backbone
from evals.backbone import Spec
from evals.rebuilt.domain import Outcome
from evals.rebuilt.entry import ENTRY_POINTS, EntryPoint
from nora.subject.obtain import default_policy
from tests.unit.eval_dispatch_capture import unit_dispatch_capture as unit_dispatch_capture
from tests.unit.test_eval_backbone import _FakeJudge
from tests.unit.test_eval_full_restore import _SHOT, _Subject
from tests.unit.test_eval_full_restore import seams as seams


@pytest.mark.parametrize(
    ("reader", "filename"),
    [
        (backbone._deployment_config, "config.toml"),
        (backbone._deployment_identity, "identity.toml"),
        (backbone._deployment_policy, "policy.toml"),
    ],
)
def test_a_deployment_file_is_read_from_the_current_deployment(
    monkeypatch, tmp_path, reader, filename,
):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for path, content in ((first, "first deployment"), (second, "second deployment")):
        path.mkdir()
        (path / filename).write_text(content, encoding="utf-8")

    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", first)
    assert reader() == "first deployment"
    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", second)
    assert reader() == "second deployment"


def test_the_room_policy_follows_the_current_deployment(monkeypatch, tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for path, room in ((first, "generated-first"), (second, "generated-second")):
        path.mkdir()
        (path / "policy.toml").write_text(
            default_policy(("signal", room)), encoding="utf-8")

    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", first)
    first_policy = backbone._deployment_policy()
    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", second)
    second_policy = backbone._deployment_policy()

    assert "generated-first" in first_policy
    assert "generated-first" not in second_policy
    assert "generated-second" in second_policy


async def test_a_draw_grades_against_the_policy_it_composed(monkeypatch, seams, tmp_path):
    """The file may change after composition; grading still reads the composed text."""
    def labeled(label):
        return default_policy(("signal", _SHOT["conversation_id"])).replace(
            'label = "the-real-group"', f'label = "{label}"')

    first = labeled("first-policy-room")
    second = labeled("second-policy-room")
    (tmp_path / "policy.toml").write_text(first, encoding="utf-8")
    (tmp_path / "identity.toml").write_text(
        '[persons.ada]\nname = "Ada"\n', encoding="utf-8")
    (tmp_path / "config.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", tmp_path)
    composed = []

    async def obtain(spec):
        composed.append(spec.policy)
        (tmp_path / "policy.toml").write_text(second, encoding="utf-8")
        subject = _Subject()
        subject.database_url = spec.database_url
        return subject

    async def drive(_subject, _case, *, now_ms):
        from nora.obs.tracing import annotate, span

        rendered = (
            '<transcript window="1" description="d">\n'
            '<m n="1" age="just now" from="Miles">x</m>\n'
            '</transcript>'
        )
        with span("chat", **{"gen_ai.operation.name": "chat"}):
            annotate(**{"gen_ai.input.messages":
                        "Right now it is Saturday 11 October 2026, 20:00 HKT.\n" + rendered})
        return Outcome(admitted=None, said=("ok",))

    monkeypatch.setattr(backbone, "obtain", obtain)
    monkeypatch.setitem(ENTRY_POINTS, "tag", EntryPoint(drive=drive, delivers_input=True))
    class BindingJudge(_FakeJudge):
        def __init__(self):
            super().__init__()
            self.bound = []

        def bind(self, config):
            self.bound.append(config)
            return self

    judge = BindingJudge()
    spec = Spec(source_url="postgresql://u:p@h/src_eval", entry="tag", judge=judge)
    case = Case(
        name="policy-binding", input="x",
        metadata={"snapshot": dict(_SHOT), "criteria": ["presence"]},
    )

    await backbone._drive(case, spec)

    assert composed == [first]
    assert len(judge.bound) == 1
    assert len(judge.calls) == 1
    facts = judge.calls[0]["facts"]
    assert "first-policy-room" in facts
    assert "second-policy-room" not in facts
