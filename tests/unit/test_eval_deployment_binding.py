"""A deployment file read binds the current deployment, not an earlier one."""

import pytest

from evals import backbone
from nora.subject.obtain import default_policy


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
