"""Cutover transforms only the named deployment inputs and refuses drift."""

import hashlib
import stat
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
import tomli_w

from evals import judge_lock, subject_config
from evals.__main__ import main as eval_main
from nora.config import ConfigError, load
from nora.persons import load_persons

REPO = Path(__file__).resolve().parents[2]
LEGACY = {
    "participation": {"enabled": False},
    "relevance_gate": {"enabled": False},
    "honcho": {"base_url": "http://generated.invalid"},
    "memory.graph": {"comprehend": {"enabled": True}},
    "memory.profile": {kind: {"enabled": True} for kind in ("person", "unit", "nora")},
    "culture": {"enabled": True},
    "notes": {"enabled": True},
    "reminders": {"enabled": True},
    "dreamer.budgets.culture": {"tool_calls": {"generated_tool": 2}},
    "memory.index.read": True,
    "memory.index.embed_images_per_hour": 50,
    "cognition.enabled": True,
    "dreamer.enabled": True,
    "lessons.render": True,
    "standing.enabled": True,
    "standing.fold_batch": 25,
    "standing.max_chars": 1000,
    "standing.working_set_max_items": 5,
    "standing.working_set_max_chars": 1000,
    "dreamer.batch_limit": 5,
    "dreamer.max_age_seconds": 60,
    "dreamer.quiet_seconds": 10,
    "dreamer.safety_lag": 10,
    "dreamer.tick_seconds": 30,
    "analytics.stimulus_horizon_seconds": 15,
    "analytics.deviation_stimuli_per_person_per_day": 5,
    "model_routes.context_filter": {"model": "generated-filter"},
}
SENTINEL = "generated-private-value"


def _put(tree, path, value):
    *parents, leaf = path.split(".")
    for key in parents:
        tree = tree.setdefault(key, {})
    tree[leaf] = value


def _has(tree, path):
    for key in path.split("."):
        if not isinstance(tree, dict) or key not in tree:
            return False
        tree = tree[key]
    return True


@pytest.fixture
def deployment(tmp_path, example_config_path, monkeypatch):
    config = tmp_path / "wiring" / "deployment.toml"
    config.parent.mkdir()
    identity = tmp_path / "roster.toml"
    identity.write_bytes((REPO / "identity.example.toml").read_bytes())
    tree = tomllib.loads(example_config_path.read_text())
    tree.update(identity_file="../roster.toml", policy_file="../rules.toml")
    tree["llm"]["reasoning_effort"] = "medium"
    lock = tmp_path / "judge.lock"
    # Unassigned whatever is committed: a test that needs an assigned lock assigns it.
    judge_lock.write_lock(replace(judge_lock.load_lock(), receipt_id=None), lock)
    monkeypatch.setattr(judge_lock, "LOCK_PATH", lock)
    return config, identity, tree, lock


def _generate(deployment, out, monkeypatch, *args):
    config, identity, tree, _ = deployment
    config.write_text(tomli_w.dumps(tree))
    monkeypatch.setattr("sys.argv", [
        "evals", "subject-config", "--deployment-config", str(config),
        "--deployment-identity", str(identity), "--out", str(out), *args,
    ])
    return eval_main()


def test_cutover_removes_exactly_the_retired_paths(deployment, tmp_path, monkeypatch, capsys):
    _, identity, tree, _ = deployment
    for path, value in LEGACY.items():
        _put(tree, path, value)
    tree.pop("judge")
    _put(tree, "lessons.check_model", "generated-independent")
    with identity.open("a") as stream:
        stream.write('\n[workspaces.generated]\nname = "retired"\n')

    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    rendered = tomllib.loads((out / "config.toml").read_text())
    assert not any(_has(rendered, path) for path in (*LEGACY, "lessons.check_model"))
    assert rendered["judge"] == {"model": "generated-independent"}
    assert rendered["llm"]["reasoning_effort"] == "medium"
    assert rendered["identity_file"] == "identity.toml"
    assert rendered["policy_file"] == "policy.toml"
    cfg = load(out / "config.toml", require_secrets=False)
    assert cfg.identity_file == out / "identity.toml" and cfg.policy_file == out / "policy.toml"
    assert "workspaces" not in tomllib.loads(cfg.identity_file.read_text())
    assert load_persons(cfg.identity_file).by_person
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].removeprefix("changed paths: ").split(", ") == sorted({
        *LEGACY, "workspaces", "lessons.check_model", "judge.model", "identity_file", "policy_file",
    })
    for name in ("config.toml", "identity.toml"):
        target = out / name
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert f"{name} sha256: {hashlib.sha256(target.read_bytes()).hexdigest()}" in lines

    assert set(subject_config.CUTOVER_REMOVED) == set(LEGACY)
    assert subject_config.CUTOVER_RENAMED == {"lessons.check_model": "judge.model"}
    assert subject_config.CUTOVER_REMOVED_IDENTITY == ("workspaces",)


@pytest.mark.parametrize("path", [path for path in LEGACY if path != "dreamer.budgets.culture"])
def test_chain_refuses_each_removed_entry(path, deployment, tmp_path, monkeypatch):
    assert _generate(deployment, tmp_path / "subject", monkeypatch) == 0
    config = tmp_path / "subject" / "config.toml"
    tree = tomllib.loads(config.read_text())
    _put(tree, path, LEGACY[path])
    config.write_text(tomli_w.dumps(tree))
    with pytest.raises(ConfigError):
        load(config, require_secrets=False)


@pytest.mark.parametrize(("kind", "path"), [
    ("config", "obs.tracing.unlisted"),
    ("config", "llm.max_tokens"),
    ("config", "model_routes.generated_unlisted"),
    ("identity", "unlisted"),
    ("duplicate", "persons"),
])
def test_cutover_refuses_before_writing(kind, path, deployment, tmp_path, monkeypatch, capsys):
    _, identity, tree, _ = deployment
    if kind == "config":
        _put(tree, path, {"model": SENTINEL} if path.startswith("model_routes.") else SENTINEL)
    elif kind == "identity":
        with identity.open("a") as stream:
            stream.write(f'\n[unlisted]\nlabel = "{SENTINEL}"\n')
    else:
        identity.write_text(
            '[persons.first]\n[[persons.first.signal]]\n'
            f'uuid = "{SENTINEL}"\n'
            '[persons.second]\n[[persons.second.signal]]\n'
            f'uuid = "{SENTINEL}"\n')
    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch) == 2
    captured = capsys.readouterr()
    assert path in captured.err
    if kind == "duplicate":
        assert "account identifier check" in captured.err
    assert SENTINEL not in captured.err + captured.out
    assert not out.exists()


def test_rendered_config_is_validated_before_either_file_is_written(
    deployment, tmp_path, monkeypatch, capsys,
):
    build = subject_config.build

    def render(example, transformed):
        text = build(example, transformed)
        return text + f'\n[unlisted]\nlabel = "{SENTINEL}"\n'

    monkeypatch.setattr(subject_config, "build", render)
    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch) == 2
    assert capsys.readouterr().err == "subject config refused: unlisted\n"
    assert not out.exists()


def test_cutover_refuses_output_inside_git_worktree(deployment, monkeypatch, capsys):
    out = REPO / "private-subject"
    assert _generate(deployment, out, monkeypatch) == 2
    assert "--out must be outside a git work tree" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize(("shape", "expected"), [
    ("unset", 2),
    ("renamed", 0),
    ("explicit", 0),
    ("pinned-route", 2),
    ("override", 0),
    ("override-collision", 2),
])
def test_independence_uses_effective_routes_without_secrets(
    shape, expected, deployment, tmp_path, monkeypatch, capsys,
):
    _, _, tree, _ = deployment
    tree.pop("judge")
    tree["llm"]["model"] = "generated-writer"
    tree["dreamer"]["model"] = ""
    if shape == "renamed":
        tree["lessons"]["check_model"] = "generated-reviewer"
    if shape == "explicit":
        tree["judge"] = {"model": "generated-reviewer"}
    if shape in {"pinned-route", "override", "override-collision"}:
        tree["judge"] = {"model": "generated-reviewer"}
        _put(tree, "model_routes.lesson_check.model", "generated-writer")
    if shape == "override":
        tree["lessons"]["enabled"] = True
        tree["judge"]["model"] = "generated-writer"
    args = {
        "override": ("--judge-model", "generated-override"),
        "override-collision": ("--judge-model", "generated-writer"),
    }.get(shape, ())

    original_open = Path.open

    def forbid_secret(path, *args, **kwargs):
        assert path.name != "secret.toml", "generation opened a credential file"
        return original_open(path, *args, **kwargs)

    def forbid_credential_read(_path):
        pytest.fail("generation attempted to read a credential file")

    monkeypatch.setattr(Path, "open", forbid_secret)
    monkeypatch.setattr("nora.secret.read", forbid_credential_read)
    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch, *args) == expected
    captured = capsys.readouterr()
    if expected == 2:
        assert "model_routes.lesson_check (lesson-check independence)" in captured.err
        assert "generated-writer" not in captured.err
        assert not out.exists()
    if shape == "override":
        assert "judge.model" in captured.out and "model_routes.lesson_check.model" in captured.out
        rendered = tomllib.loads((out / "config.toml").read_text())
        assert rendered["judge"]["model"] == "generated-override"
        assert rendered["model_routes"]["lesson_check"]["model"] == "generated-override"


def test_assigned_lock_subject_can_make_the_lesson_check_collide(
    deployment, tmp_path, monkeypatch, capsys,
):
    _, _, tree, lock_path = deployment
    tree["llm"]["model"] = "generated-writer"
    tree["dreamer"]["model"] = ""
    tree["judge"]["model"] = "generated-reviewer"
    assert _generate(deployment, tmp_path / "unassigned", monkeypatch) == 0

    judge_lock.write_lock(replace(
        judge_lock.load_lock(lock_path), subject_model="generated-reviewer",
        receipt_id="a" * 64), lock_path)
    out = tmp_path / "assigned"
    assert _generate(deployment, out, monkeypatch) == 2
    assert "lesson-check independence" in capsys.readouterr().err
    assert not out.exists()


def test_the_host_embedder_address_is_bound_and_reported(deployment, tmp_path, monkeypatch, capsys):
    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch,
                     "--embedder-url", "http://127.0.0.1:18080") == 0
    rendered = tomllib.loads((out / "config.toml").read_text())
    assert rendered["memory"]["index"]["embedder_url"] == "http://127.0.0.1:18080"
    changed = capsys.readouterr().out.splitlines()[0].removeprefix("changed paths: ")
    assert "memory.index.embedder_url" in changed.split(", ")

    plain = tmp_path / "plain"
    assert _generate(deployment, plain, monkeypatch) == 0
    assert tomllib.loads((plain / "config.toml").read_text())["memory"]["index"].get(
        "embedder_url") != "http://127.0.0.1:18080"


def test_the_embedder_address_follows_flag_then_environment_then_dotenv(
        deployment, tmp_path, monkeypatch):
    config = deployment[0]
    (config.parent / ".env").write_text("NORA_EVAL_EMBEDDER_URL=http://127.0.0.1:18092\n")

    def bound(name, *args):
        assert _generate(deployment, tmp_path / name, monkeypatch, *args) == 0
        rendered = tomllib.loads((tmp_path / name / "config.toml").read_text())
        return rendered["memory"]["index"]["embedder_url"]

    assert bound("dotenv") == "http://127.0.0.1:18092"
    monkeypatch.setenv("NORA_EVAL_EMBEDDER_URL", "http://127.0.0.1:18091")
    assert bound("environment") == "http://127.0.0.1:18091"
    assert bound("flag", "--embedder-url", "http://127.0.0.1:18090") == "http://127.0.0.1:18090"


@pytest.mark.parametrize("url", [
    "ftp://127.0.0.1:18090", "http://name@127.0.0.1:18090", "http://127.0.0.1:18090/?q=1",
    "http://127.0.0.1:18090/#f", "http://127.0.0.1:0", "http://127.0.0.1:99999", "embedder",
])
def test_a_malformed_eval_embedder_url_refuses_before_writing(
        url, deployment, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NORA_EVAL_EMBEDDER_URL", url)
    out = tmp_path / "subject"
    assert _generate(deployment, out, monkeypatch) == 2
    assert "plain http(s) upstream" in capsys.readouterr().err
    assert not out.exists()
