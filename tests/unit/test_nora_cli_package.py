"""The distribution `nora-cli`: the `nora` command where Nora is not installed, the formula by which
Homebrew installs it, and the workflow that publishes both."""

from __future__ import annotations

import argparse
import ast
import copy
import fnmatch
import hashlib
import importlib.util
import io
import json
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from nora import __version__
from nora.__main__ import build_parser as whole_parser
from nora.app.api import PRIVATE_API_BASE_URL

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages/nora-cli"
PROJECT = tomllib.loads((PACKAGE / "pyproject.toml").read_text())
WORKFLOW = ROOT / ".github/workflows/publish-cli.yml"
#: The modules of the three dependencies, and of what those need.
DEPENDENCIES = ("tomlkit", "yaml", "_yaml", "cryptography", "cffi", "_cffi_backend", "pycparser")


def loaded(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


command_line = loaded("nora_cli_main", PACKAGE / "nora_cli/main.py")
builder = loaded("build_nora_cli", ROOT / "scripts/build_nora_cli.py")
homebrew = loaded("render_homebrew_formula", ROOT / "scripts/render_homebrew_formula.py")


@pytest.fixture(scope="module")
def alone(tmp_path_factory) -> Path:
    """A folder with what the package installs and its dependencies, and nothing else."""
    folder = tmp_path_factory.mktemp("alone")
    for source in (ROOT / "nora/clients", ROOT / "nora/host_cli", PACKAGE / "nora_cli"):
        shutil.copytree(source, folder / source.relative_to(
            PACKAGE if source.is_relative_to(PACKAGE) else ROOT),
            ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "nora/__init__.py", folder / "nora")
    for name in DEPENDENCIES:
        found = importlib.util.find_spec(name)
        if found is None or found.origin is None:
            continue  # libyaml's binding is not in every wheel of PyYAML
        origin = Path(found.origin)
        source = origin.parent if found.submodule_search_locations else origin
        (folder / source.name).symlink_to(source)
    return folder


def run_alone(alone: Path, home: Path, *words: str, told: str = "",
              env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """`nora` in a Python that finds that folder and the standard library alone."""
    begin = ("import sys; sys.path.append(sys.argv.pop(1)); "
             "from nora_cli.main import main; sys.exit(main())")
    return subprocess.run(  # noqa: S603 -- this Python with a fixed script
        [sys.executable, "-I", "-S", "-B", "-c", begin, str(alone), *words], text=True,
        capture_output=True, check=False, input=told, cwd=home,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", **(env or {})})


def commands_of(parser: argparse.ArgumentParser) -> set[str]:
    (action,) = (one for one in parser._actions if isinstance(one, argparse._SubParsersAction))
    return set(action.choices)


# ── the command, where nothing else of Nora is ──────────────────────────────────────────────────

def test_the_server_cannot_be_imported_where_the_command_is_tried(alone, tmp_path):
    for module in ("nora.app", "aiohttp", "pydantic", "sqlalchemy"):
        ended = subprocess.run(  # noqa: S603 -- this Python with a fixed script
            [sys.executable, "-I", "-S", "-c",
             f"import sys; sys.path.append(sys.argv[1]); import {module}", str(alone)],
            capture_output=True, text=True, check=False, cwd=tmp_path)
        assert "ModuleNotFoundError" in ended.stderr, module


def test_it_says_its_version_which_is_noras(alone, tmp_path):
    said = run_alone(alone, tmp_path, "--version")
    assert (said.returncode, said.stdout) == (0, f"nora {__version__}\n"), said.stderr


@pytest.mark.parametrize("words", builder.HELP, ids=" ".join)
def test_every_command_explains_itself(alone, tmp_path, words):
    said = run_alone(alone, tmp_path, *words, "--help")
    assert said.returncode == 0, said.stderr
    assert said.stdout.startswith(f"usage: {' '.join(('nora', *words))} ")


def test_init_sets_her_up(alone, tmp_path):
    said = run_alone(alone, tmp_path, "init", "--non-interactive", "--dir", str(tmp_path / "her"),
                     "--platforms", "discord", "--portal")
    assert said.returncode == 0, said.stderr
    assert (tmp_path / "her/compose.yaml").read_bytes() == (
        ROOT / "deploy/public/compose.yaml").read_bytes()


def test_an_mcp_server_says_the_version_it_was_installed_with(alone, tmp_path):
    asked = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}}
    said = run_alone(alone, tmp_path, "mcp", "--url", "http://127.0.0.1:9",
                     told=json.dumps(asked) + "\n", env={"NORA_MCP_TOKEN": "grant"})
    assert json.loads(said.stdout)["result"]["serverInfo"] == {
        "name": "nora", "version": __version__}


def test_a_call_without_a_sign_in_ends_as_not_signed_in(alone, tmp_path):
    said = run_alone(alone, tmp_path, "get", "health")
    assert said.returncode == 4 and "nora login" in said.stderr


def test_the_operator_credential_comes_from_the_environment(alone, tmp_path):
    # Port 9 of this device answers nobody, so the call ends there and not at a real Nora.
    said = run_alone(alone, tmp_path, "get", "health", "--url", "http://127.0.0.1:9",
                     env={"NORA_OPERATOR_TOKEN": "made-up"})
    assert "with the operator credential" in said.stderr
    assert said.returncode == 3 and "made-up" not in said.stderr + said.stdout


# ── what it leaves to the server ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", sorted(command_line.SERVER_COMMANDS - {"serve", "db"}))
def test_a_command_of_the_server_is_refused_with_where_it_runs(name, capsys):
    assert command_line.main([name, "--token", "made-up"]) == 2
    said = capsys.readouterr().err
    assert f"docker compose exec nora uv run --no-sync python -m nora {name}\n" in said
    assert "made-up" not in said


def test_a_word_the_server_does_not_know_either_leads_to_the_one_it_does(capsys):
    assert command_line.main(["db"]) == command_line.main(["serve"]) == 2
    said = capsys.readouterr().err
    assert "python -m nora migrate\n" in said and "start it with 'nora up'" in said


def test_every_command_of_nora_is_here_or_said_to_be_in_her_container():
    here = commands_of(command_line.build_parser())
    assert here == {words[0] for words in builder.HELP if words}
    assert not here & command_line.SERVER_COMMANDS
    assert commands_of(whole_parser()) == here | command_line.SERVER_COMMANDS - {"serve", "db"}


def test_where_it_looks_for_her_is_where_she_is():
    assert command_line.PRIVATE_DOOR == PRIVATE_API_BASE_URL
    assert command_line.INSIDE.endswith(" ".join(json.loads(
        re.search(r"^ENTRYPOINT (.*)$", (ROOT / "Dockerfile").read_text(), re.M)[1])))


# ── the package ─────────────────────────────────────────────────────────────────────────────────

def test_it_asks_for_three_dependencies_with_noras_own_bounds():
    hers = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    asked = PROJECT["project"]["dependencies"]
    assert {re.split(r"[><=]", one)[0] for one in asked} == {"tomlkit", "PyYAML", "cryptography"}
    assert set(asked) <= set(hers)


def test_it_holds_no_copy_of_noras_code_and_no_version_of_its_own():
    listed = subprocess.run(["git", "ls-files", "packages/nora-cli"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.split()
    assert "packages/nora-cli/pyproject.toml" in listed
    assert not [name for name in listed if name.startswith("packages/nora-cli/nora/")]
    assert "version" not in PROJECT["project"]
    assert PROJECT["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "nora.__version__"}


def test_a_build_takes_noras_own_files_and_an_unpacked_sdist_keeps_its_own(tmp_path, monkeypatch):
    # The build backend is no dependency of Nora's, so this runs what comes before it alone.
    monkeypatch.setitem(sys.modules, "setuptools", SimpleNamespace(setup=lambda: None))
    for name in ("nora/clients", "nora/host_cli", "packages/nora-cli"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "nora/__init__.py").touch()
    (tmp_path / "LICENSE").touch()
    script = shutil.copy(PACKAGE / "setup.py", tmp_path / "packages/nora-cli")
    runpy.run_path(script)
    for name in builder.SHARED:
        assert (tmp_path / "packages/nora-cli" / name).resolve() == (tmp_path / name).resolve()

    own = tmp_path / "packages/nora-cli/nora/__init__.py"
    own.unlink()
    own.write_text("of the sdist")
    runpy.run_path(script)
    assert not own.is_symlink() and own.read_text() == "of the sdist"


def test_every_file_that_is_no_module_is_declared():
    others = {path.relative_to(ROOT / "nora").as_posix()
              for name in ("clients", "host_cli") for path in (ROOT / "nora" / name).rglob("*")
              if path.is_file() and path.suffix not in (".py", ".pyc")}
    assert PROJECT["tool"]["setuptools"]["package-data"] == {"nora.host_cli": ["templates/**"]}
    assert others and all(name.startswith("host_cli/templates/") for name in others)


METADATA = ("Name: nora-cli\nVersion: 1.2.3\nRequires-Dist: tomlkit>=0.13\n"
            "Requires-Dist: PyYAML>=6.0\nRequires-Dist: cryptography>=50.0.2\n")
TRACKED = {"LICENSE": b"free", "nora/__init__.py": b"x", "nora_cli/main.py": b"y",
           "pyproject.toml": b"z"}


def archives(changed: dict[str, bytes | None], metadata: str) -> list[tuple[Any, ...]]:
    """What `check` is given for an sdist and for a wheel; None takes a file out of them."""
    given: list[tuple[Any, ...]] = []
    for tracked, generated, said in (
            (TRACKED, sorted(builder.SDIST_METADATA), "PKG-INFO"),
            (builder.in_wheel(TRACKED, "info"),
             [f"info/{name}" for name in builder.WHEEL_METADATA], "info/METADATA")):
        files = {**dict.fromkeys(generated, b""), **tracked, said: metadata.encode(), **changed}
        given.append(({name: content for name, content in files.items() if content is not None},
                      tracked, generated, said, "1.2.3"))
    return given


def test_an_archive_with_the_tracked_files_and_its_metadata_is_taken():
    for one in archives({}, METADATA):
        builder.check(*one)


@pytest.mark.parametrize(("changed", "metadata", "why"), [
    ({}, METADATA.replace("1.2.3", "1.2.4"), "not nora-cli 1.2.3"),
    ({}, METADATA.replace("nora-cli", "nora"), "not nora-cli 1.2.3"),
    ({"nora/__init__.py": b"y"}, METADATA, "nora/__init__.py"),
    ({"nora_cli/main.py": None}, METADATA, "nora_cli/main.py"),
    ({"nora/app/api.py": b""}, METADATA, "nora/app/api.py"),
    ({"nora_cli/local_secret.py": b"x"}, METADATA, "nora_cli/local_secret.py"),
    ({"begin.pth": b"import os"}, METADATA, "begin.pth"),
    ({"other/__init__.py": b""}, METADATA, "other/__init__.py"),
    ({}, METADATA + "Requires-Dist: aiohttp>=3\n", "aiohttp"),
    ({}, METADATA + "Requires-Dist: tomlkit>=0.13\n", "asks for"),
    ({}, METADATA + "Requires-Dist: pip; extra == 'x'\n", "asks for"),
    ({}, METADATA.replace("Requires-Dist: PyYAML>=6.0\n", ""), "asks for"),
])
def test_an_archive_with_anything_else_is_refused(changed, metadata, why):
    for one in archives(changed, metadata):
        with pytest.raises(builder.BuildError, match=re.escape(why)):
            builder.check(*one)


def sdist(path: Path, *members: tuple[str, bytes | None], by: str = "somebody",
          at: int = 5) -> Path:
    """An sdist as a build backend writes it; a member without content is a link."""
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members:
            member = tarfile.TarInfo(name)
            member.uname, member.mtime, member.mode = by, at, 0o600 + at
            member.size = len(content or b"")
            if content is None:
                member.type, member.linkname = tarfile.SYMTYPE, "/etc/hosts"
            archive.addfile(member, io.BytesIO(content or b""))
    return path


@pytest.mark.parametrize("member", [("a-1/link", None), ("b-1/x", b""), ("x", b""), ("a-1/x", b"")])
def test_an_sdist_with_a_link_a_second_folder_or_a_file_twice_is_refused(tmp_path, member):
    path = sdist(tmp_path / "a-1.tar.gz", ("a-1/x", b"1"))
    assert builder.sdist_files(path) == {"x": b"1"}
    with pytest.raises(builder.BuildError, match="no plain file of its one folder, or is there"):
        builder.sdist_files(sdist(path, ("a-1/x", b"1"), member))


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_a_wheel_with_a_file_twice_is_refused(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.whl", "w") as archive:
        archive.writestr("x", "1")
        archive.writestr("x", "2")
    with pytest.raises(builder.BuildError, match="twice"):
        builder.wheel_files(tmp_path / "a.whl")


def test_an_sdist_tells_nothing_of_who_built_it_and_when(tmp_path):
    first = sdist(tmp_path / "a-1.tar.gz", ("a-1/x", b"1"), ("a-1/y", b"2"))
    second = sdist(tmp_path / "b.tar.gz", ("a-1/y", b"2"), ("a-1/x", b"1"), by="other", at=9)
    assert builder.digest(first) != builder.digest(second)
    for path in (first, second):
        builder.even_out(path, 1_000_000_000)
    assert builder.digest(first) == builder.digest(second)
    assert builder.sdist_files(first) == {"x": b"1", "y": b"2"}


def test_the_time_of_a_build_is_the_commits_unless_it_is_given(monkeypatch):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    assert builder.commit_time() == subprocess.run(
        ["git", "log", "-1", "--format=%ct"], cwd=ROOT, capture_output=True, text=True,
        check=True).stdout.strip()
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "7")
    assert builder.commit_time() == "7"


def test_an_archive_that_its_own_trial_changed_is_refused(tmp_path):
    path = tmp_path / "a.whl"
    path.write_bytes(b"1")
    built = {path: builder.digest(path)}
    builder.same(built)
    path.write_bytes(b"2")
    with pytest.raises(builder.BuildError, match="changed while they were tried"):
        builder.same(built)


def test_a_file_that_a_trial_put_beside_the_archives_or_took_away_is_refused(tmp_path):
    sdist, wheel, planted = (tmp_path / name for name in ("a.tar.gz", "a.whl", "b.whl"))
    for path in (sdist, wheel):
        path.write_bytes(b"1")
    built = {path: builder.digest(path) for path in (sdist, wheel)}
    builder.same(built)
    planted.write_bytes(b"1")
    with pytest.raises(builder.BuildError, match=re.escape("['b.whl']")):
        builder.same(built)
    planted.unlink()
    wheel.unlink()
    with pytest.raises(builder.BuildError, match=re.escape("['a.whl']")):
        builder.same(built)


def test_one_version_of_the_build_backend_makes_it():
    (backend,) = PROJECT["build-system"]["requires"]
    assert re.fullmatch(r"setuptools==\d+(\.\d+)+", backend)


@pytest.mark.network
def test_both_files_are_built_and_run_in_an_environment_of_their_own(tmp_path):
    done = subprocess.run(  # noqa: S603 -- this Python with a script of the repository
        [sys.executable, ROOT / "scripts/build_nora_cli.py", "--out", tmp_path / "dist"],
        capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert {path.name for path in (tmp_path / "dist").iterdir()} == {
        f"nora_cli-{__version__}.tar.gz", f"nora_cli-{__version__}-py3-none-any.whl"}


# ── the formula ─────────────────────────────────────────────────────────────────────────────────

URL = f"https://files.pythonhosted.org/packages/ab/cd/{'e' * 60}/nora_cli-1.2.3.tar.gz"
SHA256 = "0123456789abcdef" * 4
ANSWER: dict[str, Any] = {
    "info": {"name": "nora-cli", "version": "1.2.3"},
    "urls": [
        {"packagetype": "bdist_wheel", "yanked": False, "url": "x", "digests": {"sha256": "x"}},
        {"packagetype": "sdist", "yanked": False, "url": URL, "digests": {"sha256": SHA256}}]}


def formula() -> str:
    needs = homebrew.dependencies(PROJECT)
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    return homebrew.render(homebrew.published(ANSWER, "1.2.3"), homebrew.locked(lock, needs), needs)


def test_the_formula_installs_the_published_sdist_with_the_pinned_dependencies():
    text = formula()
    assert text.startswith("class Nora < Formula\n  include Language::Python::Virtualenv\n")
    assert f'  url "{URL}"\n  sha256 "{SHA256}"\n' in text
    pinned = {one["name"]: one["sdist"]
              for one in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
              if one["name"] in ("pyyaml", "tomlkit")}
    assert re.findall(r'resource "(.*)" do\n    url "(.*)"\n    sha256 "(.*)"', text) == [
        (name, one["url"], one["hash"].removeprefix("sha256:"))
        for name, one in sorted(pinned.items())]
    assert "virtualenv_install_with_resources" in text
    assert 'assert_match version.to_s, shell_output("#{bin}/nora --version")' in text
    assert 'system bin/"nora", "init", "--help"' in text


def test_homebrew_brings_cryptography_so_nobody_builds_it_with_rust():
    text = formula()
    assert 'depends_on "cryptography" => :no_linkage' in text
    assert not re.search(r'resource "(cryptography|cffi|pycparser)"|rust', text)


def test_ruby_reads_the_formula(tmp_path):
    if (ruby := shutil.which("ruby")) is None:
        pytest.skip("no ruby on this computer; the workflow checks each formula with it")
    (tmp_path / "nora.rb").write_text(formula())
    done = subprocess.run([ruby, "-c", tmp_path / "nora.rb"],  # noqa: S603 -- ruby reads a file
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(("field", "value"), [
    ("url", URL.replace("https:", "http:")),
    ("url", URL.replace("files.pythonhosted.org", "files.pythonhosted.org.example.com")),
    ("url", URL.replace("nora_cli-1.2.3", "nora_cli-1.2.4")),
    ("url", URL.replace("nora_cli", "nora")),
    ("url", URL + "\n"),
    ("url", URL + '"\n  system "true'),
    ("url", URL.replace("nora_cli-", "nora_cli#{1}-")),
    ("sha256", SHA256.upper()),
    ("sha256", SHA256[1:]),
    ("sha256", SHA256 + "\n"),
    ("sha256", SHA256[2:] + '"\n'),
])
def test_an_address_or_a_hash_of_another_form_writes_no_formula(field, value):
    answer = copy.deepcopy(ANSWER)
    if field == "url":
        answer["urls"][1]["url"] = value
    else:
        answer["urls"][1]["digests"]["sha256"] = value
    with pytest.raises(homebrew.FormulaError):
        homebrew.published(answer, "1.2.3")


def test_an_sdist_on_pypi_that_was_not_built_here_writes_no_formula(tmp_path, monkeypatch, capsys):
    built, said, out = tmp_path / "built", tmp_path / "pypi.json", tmp_path / "nora.rb"
    built.write_bytes(b"what was built")
    monkeypatch.setattr(sys, "argv", ["render", "--version", "1.2.3", "--pypi-json", str(said),
                                      "--sdist", str(built), "--out", str(out)])
    said.write_text(json.dumps(ANSWER))
    with pytest.raises(SystemExit) as ended:
        homebrew.main()
    assert ended.value.code == 1 and "the built one" in capsys.readouterr().err
    assert not out.exists()

    answer = copy.deepcopy(ANSWER)
    answer["urls"][1]["digests"]["sha256"] = hashlib.sha256(b"what was built").hexdigest()
    said.write_text(json.dumps(answer))
    assert homebrew.main() == 0 and out.exists()


@pytest.mark.parametrize("version", ["1.2", "v1.2.3", "1.2.3\n", "1.2.3rc1", '1.2.3"', "01.2.3"])
def test_a_version_of_another_form_writes_no_formula(version):
    answer = copy.deepcopy(ANSWER)
    answer["info"]["version"] = version
    with pytest.raises(homebrew.FormulaError, match="not a release's version"):
        homebrew.published(answer, version)


@pytest.mark.parametrize("change", [
    lambda answer: answer["info"].update(name="nora"),
    lambda answer: answer["info"].update(version="1.2.2"),
    lambda answer: answer["urls"].pop(),
    lambda answer: answer["urls"].append(answer["urls"][1]),
    lambda answer: answer["urls"][1].update(yanked=True),
    lambda answer: answer["urls"][1].pop("yanked"),
    lambda answer: answer.pop("urls"),
])
def test_an_answer_of_pypi_that_names_no_one_sdist_writes_no_formula(change):
    answer = copy.deepcopy(ANSWER)
    change(answer)
    with pytest.raises(homebrew.FormulaError):
        homebrew.published(answer, "1.2.3")


def test_a_dependency_of_a_dependency_is_a_resource_and_a_missing_one_stops_the_formula():
    def package(name: str, *needs: str, **changed: Any) -> dict[str, Any]:
        url = URL.replace("nora_cli-1.2.3", f"{name}-1.0")
        return {"name": name, "version": "1.0", "sdist": {"url": url, "hash": f"sha256:{SHA256}"},
                "dependencies": [{"name": need} for need in needs], **changed}

    found = homebrew.locked({"package": [package("b"), package("a", "b", "cryptography")]}, ["a"])
    assert [one.name for one in found] == ["a", "b"]
    for packages in ([package("a", "b")], [{"name": "a", "version": "1.0"}],
                     [package("a"), package("a")], [package("a", sdist={"url": "x"})],
                     [package("a", version='1.0"')]):
        with pytest.raises(homebrew.FormulaError):
            homebrew.locked({"package": packages}, ["a"])


# ── the workflow ────────────────────────────────────────────────────────────────────────────────

def workflow() -> dict[str, Any]:
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)  # noqa: S506 -- scalars only; keeps the `on` key


def steps(job: str) -> list[dict[str, Any]]:
    return workflow()["jobs"][job]["steps"]


def test_every_action_is_pinned_to_a_commit_and_says_its_version():
    used = re.findall(r"^\s*(?:- )?uses: (.*)$", WORKFLOW.read_text(), re.M)
    assert used
    for action in used:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", action), action


def test_every_action_is_one_this_repository_allows():
    script = ast.parse((ROOT / "scripts/configure_public_github.py").read_text())
    (allowed,) = (ast.literal_eval(value) for node in ast.walk(script) if isinstance(node, ast.Dict)
                  for key, value in zip(node.keys, node.values, strict=True)
                  if isinstance(key, ast.Constant) and key.value == "patterns_allowed")
    used = {step["uses"] for job in workflow()["jobs"] for step in steps(job) if "uses" in step}
    assert "astral-sh/setup-uv@*" in allowed and used
    assert not [action for action in used if not action.startswith("actions/")
                and not any(fnmatch.fnmatchcase(action, pattern) for pattern in allowed)]


def test_no_script_has_an_expression_written_into_it():
    scripts = [step["run"] for job in workflow()["jobs"] for step in steps(job) if "run" in step]
    assert len(scripts) >= 5
    assert not [script for script in scripts if "${{" in script]


def test_only_the_job_that_publishes_may_speak_for_the_workflow():
    said = workflow()
    assert said["permissions"] == {}
    assert {name: job["permissions"] for name, job in said["jobs"].items()} == {
        "build": {"contents": "read"}, "publish-pypi": {"id-token": "write"},
        "update-homebrew-tap": {"contents": "read"}}


def test_a_run_by_hand_publishes_nothing_unless_told_to():
    said = workflow()
    assert set(said["on"]) == {"release", "workflow_dispatch"}
    assert said["on"]["release"] == {"types": ["published"]}
    inputs = said["on"]["workflow_dispatch"]["inputs"]
    assert (inputs["dry_run"]["type"], inputs["dry_run"]["default"]) == ("boolean", "true")
    assert inputs["tag"]["required"] == "true"


@pytest.mark.parametrize(("values", "builds", "publishes"), [
    ({}, True, True),
    ({"github.repository": "someone/nora"}, False, None),
    ({"github.event.release.draft": True}, False, None),
    ({"github.event.release.prerelease": True}, False, None),
    ({"github.event.release.tag_name": "deploy-1"}, False, None),
    ({"github.event_name": "workflow_dispatch", "inputs.dry_run": True}, True, False),
    ({"github.event_name": "workflow_dispatch"}, True, True),
    ({"github.event_name": "workflow_dispatch", "github.ref": "refs/heads/other"}, True, False),
    ({"vars.NORA_PUBLISH_CLI": ""}, True, False),
    ({"vars.NORA_PUBLISH_CLI": "false"}, True, False),
    ({"vars.NORA_PUBLISH_CLI": "", "github.event_name": "workflow_dispatch"}, True, False),
])
def test_only_a_stable_release_is_published_and_only_once_the_owner_allows_it(
        values, builds, publishes):
    known = {"github.repository": "mikeng-io/nora", "github.event_name": "release",
             "github.ref": "refs/heads/master", "github.event.release.draft": False,
             "github.event.release.prerelease": False,
             "github.event.release.tag_name": "v1.2.3", "inputs.dry_run": False,
             "vars.NORA_PUBLISH_CLI": "true", **values}

    def holds(job: str) -> bool:
        text = workflow()["jobs"][job]["if"]
        for name in sorted(known, key=len, reverse=True):
            text = re.sub(rf"(?<![\w.]){re.escape(name)}(?![\w.])", repr(known[name]), text)
        text = re.sub(r"!(?!=)", " not ", text.replace("&&", " and ").replace("||", " or "))
        return bool(eval(text, {"__builtins__": {}, "startsWith": str.startswith}))  # noqa: S307 -- repo-owned expression

    assert holds("build") is builds
    if publishes is not None:
        assert holds("publish-pypi") is publishes


def test_what_is_published_was_tried_first_and_is_the_release():
    said = workflow()["jobs"]
    names = [step.get("run", step.get("uses", "")) for step in said["build"]["steps"]]
    built = next(i for i, text in enumerate(names) if "build_nora_cli.py" in text)
    assert '--version "$VERSION"' in names[built]
    assert names[built + 1].startswith("actions/upload-artifact@")
    assert said["publish-pypi"]["needs"] == "build"
    assert said["publish-pypi"]["environment"]["name"] == "pypi"
    download, uv, publish = said["publish-pypi"]["steps"]
    assert download["with"] == {"name": said["build"]["steps"][built + 1]["with"]["name"],
                                "path": "dist"}
    assert uv in said["build"]["steps"], "the same uv, at the same commit"
    # With --check-url uv leaves out a file PyPI has, and ends with an error if its bytes differ.
    assert publish["run"].split() == [
        "uv", "publish", "--trusted-publishing", "always", "--check-url",
        "https://pypi.org/simple/", "dist/*.tar.gz", "dist/*.whl"]
    assert "env" not in publish


def test_the_formula_is_of_the_sdist_that_was_built():
    said = workflow()["jobs"]["update-homebrew-tap"]
    assert said["needs"] == ["build", "publish-pypi"] and "if" not in said
    assert said["environment"] == "homebrew-tap"
    at = next(i for i, step in enumerate(said["steps"]) if "render_homebrew" in step.get("run", ""))
    assert said["steps"][at - 1]["with"] == {"name": "nora-cli", "path": "dist"}
    assert '--sdist "dist/nora_cli-$VERSION.tar.gz"' in said["steps"][at]["run"]


@pytest.mark.parametrize(("tag", "state", "version"), [
    ("v1.2.3", "false false", "1.2.3"), ("v1.2.3", "true false", None),
    ("v1.2.3", "false true", None), ("1.2.3", "false false", None),
    ("v1.2.3-rc1", "false false", None), ("v1.2.3; id", "false false", None)])
def test_a_tag_that_is_no_stable_release_ends_the_run(tmp_path, tag, state, version):
    ended, told = run_step(tmp_path, steps("build")[0], state, TAG=tag)
    assert (ended.returncode == 0) is (version is not None), ended.stderr
    assert told == ("" if version is None else f"version={version}\n")


@pytest.mark.parametrize(("has_token", "latest", "updates"), [
    ("false", "v1.2.3", False), ("true", "v1.2.3", True), ("true", "v1.2.4", False)])
def test_the_tap_is_left_alone_without_its_token_or_for_an_older_release(
        tmp_path, has_token, latest, updates):
    (step,) = (one for one in steps("update-homebrew-tap") if one.get("id") == "tap")
    ended, told = run_step(tmp_path, step, latest, HAS_TOKEN=has_token, VERSION="1.2.3")
    assert ended.returncode == 0, ended.stderr
    assert told == ("update=true\n" if updates else "")
    assert ("::notice::" in ended.stdout) is not updates


def test_the_taps_token_goes_to_the_taps_checkout_alone():
    after = [step for step in steps("update-homebrew-tap")
             if step.get("if") == "steps.tap.outputs.update == 'true'"]
    assert len(after) == 2, "the checkout of the tap, and the push"
    assert after[0]["with"]["repository"] == "mikeng-io/homebrew-tap"
    used = [line.strip() for line in WORKFLOW.read_text().splitlines() if "secrets." in line]
    assert used == ["HAS_TOKEN: ${{ secrets.HOMEBREW_TAP_TOKEN != '' }}",
                    "token: ${{ secrets.HOMEBREW_TAP_TOKEN }}"]


def run_step(folder: Path, step: dict[str, Any], answer: str,
             **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """A step's own script, with a `gh` that gives `answer`; and what it told the later steps."""
    gh, output = folder / "gh", folder / "output"
    gh.write_text(f"#!/bin/sh\necho '{answer}'\n")
    gh.chmod(0o755)
    output.touch()
    ended = subprocess.run(["bash", "-c", step["run"]], text=True,  # noqa: S603 -- a step of the repository
                           capture_output=True, check=False,
                           env={"PATH": f"{folder}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output),
                                **env})
    return ended, output.read_text()
