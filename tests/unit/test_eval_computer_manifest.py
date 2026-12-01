"""An eval computer run has one private scope-owned proxy manifest."""

import json
import stat
import sys

import pytest

from evals import computer_scope
from evals.__main__ import main
from evals.computer_scope import new_eval_computer_scope
from nora.subject.computer_manifest import ComputerManifest, computer_run_directory
from nora.subject.eval_evidence import EvidenceError

SCOPE = "e7a1c0de" + "ad" * 12


@pytest.fixture(autouse=True)
def _run_root(tmp_path, monkeypatch):
    monkeypatch.setenv("NORA_COMPUTER_STATE_DIR", str(tmp_path))


def test_run_manifest_and_ca_are_private_and_owned_by_the_scope():
    manifest = ComputerManifest.create(SCOPE)
    assert stat.S_IMODE(manifest.directory.stat().st_mode) == 0o700
    assert {entry.name: stat.S_IMODE(entry.stat().st_mode)
            for entry in manifest.directory.iterdir()} == {
        "ca.pem": 0o600, "ca-key.pem": 0o600, "proxy.json": 0o600,
    }
    restored = ComputerManifest.read(SCOPE)
    assert restored.port == manifest.port and restored.ca == manifest.ca
    assert restored.request_token == manifest.request_token
    assert restored.browser_token == manifest.browser_token
    assert manifest.browser_authorization != manifest.command_authorization
    other = ComputerManifest.create(new_eval_computer_scope())
    assert other.ca.public_key() != manifest.ca.public_key()
    assert other.request_token != manifest.request_token
    assert other.browser_token != manifest.browser_token
    ComputerManifest.discard(SCOPE)
    assert not manifest.directory.exists() and other.directory.exists()


def test_manifest_for_another_scope_is_refused():
    manifest = ComputerManifest.create(SCOPE)
    path = manifest.directory / "proxy.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "scope": new_eval_computer_scope()}))
    with pytest.raises(EvidenceError, match="belongs to another scope"):
        ComputerManifest.read(SCOPE)


@pytest.mark.parametrize("defect", ["absent", "public", "symlink", "invalid-port", "foreign-ca"])
def test_missing_or_unusable_manifest_is_refused(defect):
    if defect != "absent":
        manifest = ComputerManifest.create(SCOPE)
        path = manifest.directory / "proxy.json"
        if defect == "public":
            path.chmod(0o644)
        elif defect == "symlink":
            saved = path.rename(path.with_suffix(".backup"))
            path.symlink_to(saved)
        elif defect == "invalid-port":
            data = json.loads(path.read_text())
            path.write_text(json.dumps({**data, "port": 0}))
        else:
            other = ComputerManifest.create(new_eval_computer_scope())
            manifest.ca_path.write_bytes(other.ca_path.read_bytes())
    with pytest.raises(EvidenceError, match="manifest is unavailable"):
        ComputerManifest.read(SCOPE)


def test_non_eval_scope_has_no_manifest_path():
    with pytest.raises(EvidenceError, match="reserved eval computer scope"):
        computer_run_directory("ab" * 16)


def test_run_entrypoint_refuses_a_missing_manifest_before_loading_the_plan(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "evals", "run", "--computer-scope", SCOPE, "--plan", "absent-generated-plan.json",
    ])
    assert main() == 2
    assert "eval computer proxy manifest is unavailable" in capsys.readouterr().err


def test_scope_cli_creates_manifest_on_up_and_discards_key_on_down(tmp_path, monkeypatch, capsys):
    wrapper = tmp_path / "scope-wrapper"
    wrapper.write_text("""#!/bin/sh
key="$NORA_COMPUTER_STATE_DIR/eval-runs/$3/ca-key.pem"
case "$1:$2" in
    scope:eval-up) [ -f "$key" ] && printf '%s\\n' "$3" > "$NORA_COMPUTER_STATE_DIR/active" ;;
    scope:destroy) [ -f "$key" ] && [ "$(cat "$NORA_COMPUTER_STATE_DIR/active")" = "$3" ] &&
                   rm "$NORA_COMPUTER_STATE_DIR/active" ;;
    *) exit 2 ;;
esac
""")
    wrapper.chmod(0o700)
    monkeypatch.setattr(computer_scope, "_WRAPPER", wrapper)
    assert computer_scope.computer_scope_main(["up"]) == 0
    scope = capsys.readouterr().out.strip()
    manifest = ComputerManifest.read(scope)
    assert (tmp_path / "active").read_text().strip() == scope
    key = manifest.directory / "ca-key.pem"
    assert key.is_file()
    assert computer_scope.computer_scope_main(["down", scope]) == 0
    assert not key.exists() and not manifest.directory.exists()
    assert not (tmp_path / "active").exists()
