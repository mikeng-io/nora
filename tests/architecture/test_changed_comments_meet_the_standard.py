from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.check_comments import main
from scripts.comment_lexer import js_comments

ROOT = Path(__file__).resolve().parents[2]
LONG_BLOCK = "# First.\n# Second.\n# Third.\n# Fourth.\n"
CATALOG = "nora/agent/catalog/entries/__init__.py"
REGISTRAR = "nora/example/adapters/tools/__init__.py"
TOOL = "nora/example/adapters/tools/handlers.py"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: S603


def _stage(root: Path, path: str, source: str | bytes) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(source.encode() if isinstance(source, str) else source)
    _git(root, "add", "--", path)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.hooksPath", "/dev/null")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _git(tmp_path, "commit", "-qm", "empty", "--allow-empty")
    return tmp_path


@pytest.mark.parametrize(
    ("source", "within_limit", "kind"),
    [
        (LONG_BLOCK, "# First.\n# Second.\n# Third.\n", "comment block"),
        (
            'def _helper():\n    """First.\n    Second."""\n',
            'def _helper():\n    """First."""\n',
            "private function",
        ),
        (
            'async def helper():\n    """First.\n    Second.\n    Third.\n    Fourth."""\n',
            'async def helper():\n    """\n    First.\n\n    Second.\n    Third.\n    """\n',
            "public function",
        ),
        (
            'class Sample:\n    """First.\n    Second.\n    Third.\n    Fourth."""\n',
            'class Sample:\n    """First.\n    Second.\n    Third."""\n',
            "class",
        ),
        (
            '"""First.\nSecond.\nThird.\nFourth.\nFifth.\nSixth."""\n',
            '"""First.\nSecond.\nThird.\nFourth.\nFifth."""\n',
            "module",
        ),
    ],
    ids=["comment-block", "private-function", "public-function", "class", "module"],
)
def test_length_blocks_over_limit_and_accepts_its_boundary(
    repo, capsys, source, within_limit, kind
):
    _stage(repo, "sample.py", source)
    assert main(["--staged"], root=repo) == 1
    assert f": {kind} has" in capsys.readouterr().err
    _stage(repo, "sample.py", within_limit)
    assert main(["--staged"], root=repo) == 0


def test_only_the_catalog_registered_callable_has_no_length_limit(repo, capsys):
    _stage(repo, CATALOG, '_KEY_ORDER = ["render_view"]\n')
    _stage(
        repo,
        REGISTRAR,
        "from nora.agent.toolkit.spec import _spec\n"
        "from .handlers import factory\n"
        "def build():\n"
        "    handler = factory()\n"
        '    return _spec("render_view", handler)\n',
    )
    long_doc = '"""First.\n        Second.\n        Third.\n        Fourth.\n        Fifth."""\n'
    registered = f"def factory():\n    def render():\n        {long_doc}    return render\n"
    unrelated = f"def helper():\n    def render():\n        {long_doc}    return render\n"
    _stage(repo, TOOL, registered + unrelated)
    assert main(["--staged"], root=repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        f"{TOOL}:11: public function has 5 lines (limit 3) (docs/engineering/comments.md)"
    ]
    _stage(repo, TOOL, registered)
    assert main(["--staged"], root=repo) == 0
    _stage(repo, TOOL, registered.replace("Fifth.", "TODO: document the inputs."))
    assert main(["--staged"], root=repo) == 1
    assert "work item" in capsys.readouterr().err


def test_pass_owned_tool_requires_a_matching_native_declaration(repo, capsys):
    doc = '"""First.\n        Second.\n        Third.\n        Fourth."""\n'
    source = (
        "from nora.agent.toolkit.spec import _spec\n"
        "from nora.agent.catalog.model import NativeTool\n"
        'PASS_TOOLS = {"render_view": NativeTool(4)}\n'
        "def build(review):\n"
        f"    def render():\n        {doc}"
        f"    def grade():\n        {doc}"
        '    return _spec("render_view", grade if review else render,\n'
        '                 declared=PASS_TOOLS["render_view"])\n'
    )
    _stage(repo, REGISTRAR, source)
    assert main(["--staged"], root=repo) == 0
    _stage(repo, REGISTRAR, source.replace("NativeTool(4)", "4"))
    assert main(["--staged"], root=repo) == 1
    assert capsys.readouterr().err.count("public function has 4 lines") == 2


def test_a_plugin_catalogue_tool_and_a_constant_tool_name_are_tools(repo, capsys):
    doc = '"""First.\n        Second.\n        Third.\n        Fourth."""\n'
    factory = f"def make():\n    def render():\n        {doc}    return render\n"
    _stage(repo, CATALOG, '_KEY_ORDER = ["skills"]\n')
    _stage(repo, "plugins/x/x/tools.py", factory)
    _stage(repo, "plugins/x/x/catalog.py", 'TOOLS = {"render_view": NativeTool(4)}\n')
    _stage(
        repo,
        "plugins/x/x/plugin.py",
        "def specs(wire):\n"
        "    from .tools import make\n"
        '    return wire({"render_view": lambda d: make()})\n',
    )
    _stage(
        repo,
        REGISTRAR,
        'NAME = "skills"\n'
        f"def build():\n    async def skills():\n        {doc}"
        "    return ToolSpec(name=NAME, call=skills)\n",
    )
    assert main(["--staged"], root=repo) == 0, capsys.readouterr().err
    _stage(repo, "plugins/x/x/catalog.py", "TOOLS = {}\n")
    assert main(["--staged"], root=repo) == 1
    assert capsys.readouterr().err.startswith("plugins/x/x/tools.py:3: public function has 4")


def test_rename_carries_a_violation_but_editing_the_block_does_not(repo, capsys):
    _stage(repo, "old.py", LONG_BLOCK + "# It used to be open.\n")
    _git(repo, "commit", "-qm", "legacy")
    _git(repo, "mv", "old.py", "new.py")
    _git(repo, "commit", "-qm", "rename")
    assert main(["--base", "HEAD^"], root=repo) == 0
    _stage(repo, "new.py", LONG_BLOCK.replace("Third.", "Changed.") + "# It used to be open.\n")
    _git(repo, "commit", "-qm", "edit")
    assert main(["--base", "HEAD^^"], root=repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "new.py:1: comment block has 5 lines (limit 3) (docs/engineering/comments.md)"
    ]


def test_move_carries_each_violation_once_across_changed_files(repo, capsys):
    _stage(repo, "old.py", LONG_BLOCK + "# It used to be open.\nold = 1\n")
    _git(repo, "commit", "-qm", "legacy")
    _stage(repo, "old.py", "old = 1\n")
    moved = (
        "def wrapper():\n"
        + "".join(f"    {line}\n" for line in (LONG_BLOCK + "# It used to be open.\n").splitlines())
        + "    return 1\n"
    )
    _stage(repo, "new.py", moved)
    assert main(["--staged"], root=repo) == 0
    _stage(repo, "new.py", moved.replace("It used to be open.", "Formerly open."))
    assert main(["--staged"], root=repo) == 1
    assert "new.py:6: history" in capsys.readouterr().err


def test_unchanged_violation_cannot_justify_an_additional_copy(repo, capsys):
    _stage(repo, "old.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "legacy")
    _stage(repo, "new.py", LONG_BLOCK)
    assert main(["--staged"], root=repo) == 1
    assert "new.py:1: comment block" in capsys.readouterr().err
    _stage(repo, "old.py", LONG_BLOCK + "code = 1\n")
    assert main(["--staged"], root=repo) == 1
    assert "new.py:1: comment block" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("rule", "hit", "allowed"),
    [
        ("log marker", "See 2026-01-05.", "Wait at most 30 s."),
        ("log marker", "Tracked in PR #42.", "A color such as #123abc is valid."),
        ("log marker", "Governed by DEC-42.", "Read up to 42 items."),
        ("history", "It used to block.", "This is used to bound retries."),
        ("history", "It was renamed.", "Use no longer than three lines."),
        ("review or incident", "The reviewer found this.", "Use linear regression."),
        ("review or incident", "Handle the regression.", "Capture the incident id."),
        ("measurement narrative", "We saw 40 retries.", "Latency is measured in ms."),
        ("measurement narrative", "Measured 40 retries.", "Measured in seconds."),
        ("named test", "Check tests/unit/test_widget.py.", "Read test_widget data."),
        ("named test", "Check pkg::test_widget.", "Use a test fixture."),
        ("work item", "TODO: replace this.", "Read the TODO_COUNT field."),
        ("work item", "FIXME XXX HACK", "Treat xxx as a suffix."),
    ],
    ids=[
        "date",
        "pr-number",
        "decision",
        "used-to",
        "renamed",
        "review",
        "incident",
        "we-saw",
        "measured",
        "test-path",
        "test-selector",
        "todo",
        "work-markers",
    ],
)
def test_banned_content_matches_a_hit_and_accepts_a_near_miss(repo, capsys, rule, hit, allowed):
    _stage(repo, "sample.py", f'"""Module.\n{allowed}\n"""\nvalue = 1  # {allowed}\n')
    _git(repo, "commit", "-qm", "near miss")
    _stage(repo, "sample.py", f'"""Module.\n{hit}\n"""\nvalue = 1  # {hit}\n')
    assert main(["--staged"], root=repo) == 1
    assert f"sample.py:2: {rule}" in capsys.readouterr().err
    _git(repo, "commit", "-qm", "legacy")
    _stage(repo, "sample.py", f'"""Module.\n{hit}\n"""\nvalue = 2  # {hit}\n# {allowed}\n')
    assert main(["--staged"], root=repo) == 0


@pytest.mark.parametrize(
    ("suffix", "prefix", "code"),
    [
        ("go", "//", 'package sample\nvar s = "https://host/TODO"\n'),
        ("go", "/*", "package sample\nvar s = `first\n/* TODO */\nlast`\n"),
        ("ts", "//", 'const url: string = "https://host/TODO";\n'),
        ("tsx", "/*", 'const x = <span title="/* TODO */" />;\n'),
        ("js", "//", "const s = `first\n// TODO\nlast`;\n"),
        ("mjs", "/*", 'const s = "/* TODO */";\n'),
        ("toml", "#", 'message = """\n# TODO: literal text\n"""\n'),
    ],
    ids=["go-line", "go-block", "ts", "tsx", "js", "mjs", "toml"],
)
def test_other_languages_check_full_line_comments_and_ignore_strings(
    repo, capsys, suffix, prefix, code
):
    path = f"sample.{suffix}"
    if prefix == "/*":
        bad = "/* First.\n * Second.\n * Third.\n * TODO: replace.\n */\n"
        good = "/* First.\n * Second.\n * Third.\n */\n"
    else:
        good = "".join(f"{prefix} {text}.\n" for text in ("First", "Second", "Third"))
        bad = good + f"{prefix} TODO: replace.\n"
    _stage(repo, path, code + bad)
    assert main(["--staged"], root=repo) == 1
    errors = capsys.readouterr().err
    assert "comment block has 4 lines" in errors
    assert "work item" in errors
    _stage(repo, path, code + good)
    assert main(["--staged"], root=repo) == 0


def test_worktree_cannot_override_the_staged_blob(repo, capsys):
    _stage(repo, "sample.py", LONG_BLOCK)
    (repo / "sample.py").write_text("# Fine.\n")
    assert main(["--staged"], root=repo) == 1
    assert "sample.py:1: comment block" in capsys.readouterr().err
    _stage(repo, "sample.py", "# Fine.\n")
    (repo / "sample.py").write_text(LONG_BLOCK)
    assert main(["--staged"], root=repo) == 0


def _stage_upstream_merge(repo: Path) -> None:
    _git(repo, "branch", "topic")
    _git(repo, "switch", "-c", "upstream")
    _stage(repo, "shared.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "upstream legacy")
    _git(repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    _git(repo, "switch", "topic")
    _git(repo, "merge", "--no-ff", "--no-commit", "upstream")


@pytest.mark.parametrize("mode", ["staged", "base"])
def test_merge_carries_only_matching_occurrences_in_the_same_path(repo, capsys, mode):
    _stage_upstream_merge(repo)
    if mode == "base":
        _git(repo, "commit", "-qm", "merge upstream")
    args = ["--staged"] if mode == "staged" else ["--base", "HEAD^1"]
    assert main(args, root=repo) == 0
    assert capsys.readouterr().err == ""

    _stage(repo, "shared.py", LONG_BLOCK + "\n" + LONG_BLOCK.replace("Fourth.", "New."))
    if mode == "base":
        _git(repo, "commit", "-qm", "edit merged source")
        args = ["--base", "HEAD~2"]
    assert main(args, root=repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "shared.py:6: comment block has 4 lines (limit 3) (docs/engineering/comments.md)"
    ]


def test_unresolvable_master_ref_neither_errors_nor_carries(repo, capsys):
    _stage_upstream_merge(repo)
    _git(repo, "commit", "-qm", "merge upstream")
    _git(repo, "symbolic-ref", "refs/remotes/origin/master", "refs/heads/absent")
    assert main(["--base", "HEAD^1"], root=repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "shared.py:1: comment block has 4 lines (limit 3) (docs/engineering/comments.md)"
    ]


def test_many_changed_files_use_a_bounded_number_of_git_processes(repo, monkeypatch, capsys):
    for i in range(40):
        _stage(repo, f"sample{i}.py", "value = 0\n")
    _git(repo, "commit", "-qm", "forty Python files")
    for i in range(40):
        _stage(repo, f"sample{i}.py", "value = 1\n")
    path = "sample with\na newline.py"
    _stage(repo, path, LONG_BLOCK)
    trace = repo / ".git" / "command.trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    assert main(["--staged"], root=repo) == 1
    assert f"{path}:1: comment block" in capsys.readouterr().err
    commands = [line for line in trace.read_text().splitlines() if "built-in: git " in line]
    assert 2 <= len(commands) <= 8, commands


@pytest.mark.parametrize("invalid", ["def invalid(:\n", b"# \xff\n"], ids=["syntax", "encoding"])
def test_unparseable_or_undecodable_head_exits_two(repo, capsys, invalid):
    _stage(repo, "sample.py", invalid)
    _git(repo, "commit", "-qm", "bad source")
    assert main(["--base", "HEAD^"], root=repo) == 2
    assert "sample.py" in capsys.readouterr().err


def test_unresolvable_base_exits_two(repo, capsys):
    assert main(["--base", "not-a-revision"], root=repo) == 2
    assert "revision" in capsys.readouterr().err
    assert main(["--base", "HEAD"], root=repo) == 0


def test_report_only_succeeds_at_any_density_and_appends_job_summary(repo, tmp_path):
    _stage(repo, "sample.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "all comments")
    summary = tmp_path / "job-summary"
    result = subprocess.run(
        [sys.executable, "-m", "scripts.check_comments", "--report"],
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(ROOT), "GITHUB_STEP_SUMMARY": str(summary)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "| Python | 4 | 0 | 0 | 100.0% |" in result.stdout
    assert summary.read_text() == result.stdout + "\n"


@pytest.mark.parametrize("entry", ["pre-commit", "contracts-job"])
def test_enforcement_is_wired_to_the_changed_scope(entry):
    if entry == "pre-commit":
        hook = (ROOT / ".githooks/pre-commit").read_text()
        assert "python -m scripts.check_comments --staged" in hook
    else:
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        assert any(
            step.get("if") == "github.event_name == 'pull_request'"
            and step.get("env", {}).get("BASE_SHA") == "${{ github.event.pull_request.base.sha }}"
            and step.get("env", {}).get("BASE_REF") == "${{ github.event.pull_request.base.ref }}"
            and "${{" not in step["run"]
            and step["run"]
            == ('uv run python -m scripts.check_comments --base "$BASE_SHA" --base-ref "$BASE_REF"')
            for step in workflow["jobs"]["contracts"]["steps"]
            if "run" in step
        )


@pytest.mark.parametrize("ref, expected", [("master", 1), ("integration", 0)])
def test_target_branch_selects_enforcement_or_warnings(repo, capsys, monkeypatch, ref, expected):
    _stage(repo, "sample.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "add comments")
    summary = repo / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert main(["--base", "HEAD^", "--base-ref", ref], root=repo) == expected
    captured = capsys.readouterr()
    if expected:
        assert "sample.py:1: comment block" in captured.err
        assert "::warning" not in captured.out
    else:
        assert "::warning file=sample.py,line=1::comment block has 4 lines" in captured.out
        assert "sample.py:1</code> comment block" in summary.read_text()


def test_warning_mode_preserves_a_head_parse_error(repo, capsys):
    _stage(repo, "bad.py", "def invalid(:\n")
    _git(repo, "commit", "-qm", "invalid")
    assert main(["--base", "HEAD^", "--base-ref", "integration"], root=repo) == 2
    assert "bad.py" in capsys.readouterr().err


def test_base_ref_requires_an_explicit_base(repo, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--staged", "--base-ref", "integration"], root=repo)
    assert exc.value.code == 2
    assert "--base-ref requires --base" in capsys.readouterr().err


@pytest.mark.parametrize("ref", ["refs/heads/master", "origin/master"])
def test_a_qualified_master_ref_still_enforces(repo, ref):
    _stage(repo, "sample.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "add comments")
    assert main(["--base", "HEAD^", "--base-ref", ref], root=repo) == 1


@pytest.mark.parametrize("ref", ["", "   ", " master", "feature branch"])
def test_a_blank_or_padded_target_branch_is_an_error(repo, capsys, ref):
    _stage(repo, "sample.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "add comments")
    with pytest.raises(SystemExit) as exc:
        main(["--base", "HEAD^", "--base-ref", ref], root=repo)
    assert exc.value.code == 2
    assert "--base-ref must name a branch" in capsys.readouterr().err


def test_warning_escapes_path_as_one_annotation_property(repo, capsys):
    _stage(repo, "comma,percent%::name\n::error.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "add comments in a path with delimiters")
    assert main(["--base", "HEAD^", "--base-ref", "integration"], root=repo) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1].startswith(
        "::warning file=comma%2Cpercent%25%3A%3Aname%0A%3A%3Aerror.py,line=1::comment block"
    )
    assert sum(line.startswith("::warning") for line in lines) == 1
    assert not any(line.startswith("::error") for line in lines)


def test_comparison_ignores_upstream_changes_a_branch_has_not_merged(repo, capsys):
    _stage(repo, "legacy.py", LONG_BLOCK)
    _git(repo, "commit", "-qm", "carry legacy")
    _git(repo, "branch", "topic")
    _git(repo, "switch", "-c", "upstream")
    _stage(repo, "legacy.py", "# Short.\n")
    _stage(repo, "only-upstream.py", LONG_BLOCK.replace("Fourth.", "Only upstream."))
    _git(repo, "commit", "-qm", "upstream edits")
    _git(repo, "switch", "topic")
    _stage(repo, "legacy.py", LONG_BLOCK + "value = 1\n")
    _git(repo, "commit", "-qm", "edit branch code")
    assert main(["--base", "upstream"], root=repo) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("source", "hit"),
    [
        ("# Token used to verify signatures.\n", "It used to be open."),
        ("# This field is not used to route turns.\n", "They used to route turns."),
        ("# Return the previously cached response.\n", "It previously was open."),
        (
            "# Return the household label when the fix sits inside a saved place.\n",
            "Found in review.",
        ),
        ('"""The difference is\nmeasured against the wire payload."""\n', "Measured 40 retries."),
        ("# Keep a regression test with the adapter.\n", "Handle the regression."),
        ("# Nothing was measured when the read fails.\n", "We measured 40 retries."),
    ],
    ids=[
        "token-purpose",
        "negative-purpose",
        "cached-response",
        "location-fix",
        "wrapped-unit",
        "regression-test",
        "passive-binding",
    ],
)
def test_ordinary_comment_prose_does_not_match_narrative_rules(repo, capsys, source, hit):
    _stage(repo, "sample.py", source)
    assert main(["--staged"], root=repo) == 0
    assert capsys.readouterr().err == ""
    _stage(repo, "sample.py", f"# {hit}\n")
    assert main(["--staged"], root=repo) == 1
    assert "sample.py:1:" in capsys.readouterr().err


def test_go_raw_string_ending_in_backslash_exposes_following_comments(repo, capsys):
    source = "package main\nvar a = `\\`\n" + "// TODO: note.\n" * 4 + "var next = `tail`\n"
    _stage(repo, "sample.go", source)
    assert main(["--staged"], root=repo) == 1
    assert "sample.go:3: comment block has 4 lines" in capsys.readouterr().err


@pytest.mark.parametrize(
    "source",
    [
        "export const ratio = a / b; // don't strip /* glob\n",
        'const re = /"/; // note " /*\n',
        "const x = a / b; /*\n// First.\n// Second.\n// Third.\n// Fourth.\n*/\n",
    ],
    ids=["division-before-apostrophe", "regex-containing-quote", "division-before-inline-block"],
)
def test_javascript_ignores_inline_comments_after_division_and_regex(repo, capsys, source):
    _stage(repo, "sample.js", source)
    assert main(["--staged"], root=repo) == 0
    assert capsys.readouterr().err == ""
    _stage(repo, "sample.js", source + "// TODO: note.\n")
    assert main(["--staged"], root=repo) == 1
    assert "work item" in capsys.readouterr().err


def test_adversarial_regex_candidate_preserves_comments_after_the_line(repo, capsys):
    _stage(repo, "sample.js", "/[" * 20_000 + "\n// TODO: note.\n")
    assert main(["--staged"], root=repo) == 1
    assert "sample.js:2: work item" in capsys.readouterr().err


def test_adversarial_regex_candidate_has_a_linear_character_budget():
    class CountedText(str):
        reads = 0

        def __getitem__(self, key):
            value = super().__getitem__(key)
            self.reads += len(value)
            return value

    source = CountedText("/[" * 100_000 + "\n// note.\n")
    assert list(js_comments(source)) == [(200_001, 200_009, True)]
    assert 200_000 <= source.reads <= len(source) + 16


@pytest.mark.parametrize("dependency", ["package", "external"])
def test_registered_callable_resolution_handles_packages_and_external_imports(
    repo, capsys, dependency
):
    _stage(repo, CATALOG, '_KEY_ORDER = ["render_view"]\n')
    if dependency == "package":
        _stage(
            repo,
            "nora/example/adapters/tools/handlers/__init__.py",
            'def render():\n    """First.\n    Second.\n    Third.\n    Fourth."""\n',
        )
        imports = "from .handlers import render\n"
        call = "render"
        helper = ""
        expected = 0
    else:
        imports = "from functools import partial\n"
        call = "partial(str, 'value')"
        helper = 'def _helper():\n    """First.\n    Second."""\n    return 1\n'
        expected = 1
    _stage(
        repo,
        REGISTRAR,
        "from nora.agent.toolkit.spec import _spec\n"
        + imports
        + helper
        + f'def build():\n    return _spec("render_view", {call})\n',
    )
    assert main(["--staged"], root=repo) == expected
    if expected:
        assert "private function has 2 lines" in capsys.readouterr().err


def test_staged_path_can_start_with_a_merge_stage_number(repo, capsys):
    _stage(repo, "0:entry.py", LONG_BLOCK)
    _stage(repo, "3:entry.py", LONG_BLOCK)
    assert main(["--staged"], root=repo) == 1
    assert {line.split(":1:")[0] for line in capsys.readouterr().err.splitlines()} == {
        "0:entry.py",
        "3:entry.py",
    }
