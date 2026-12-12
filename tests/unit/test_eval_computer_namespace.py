from __future__ import annotations

import json
import sys

from evals.computer_scope import new_eval_computer_scope
from nora.domain.computer import computer_unit_scope, is_eval_computer_scope
from tests.unit.nora_computer_harness import _SBX, Host

SCOPE = "e7a1c0de00112233445566778899aabb"
BOX = "nora-computer-" + SCOPE[:12]


def test_generated_namespace_is_reserved_and_has_96_random_bits():
    scopes = {new_eval_computer_scope() for _ in range(32)}
    assert len(scopes) == 32
    assert all(s.startswith("e7a1c0de") and len(s[8:]) == 24 for s in scopes)
    assert all(is_eval_computer_scope(s) for s in scopes)
    for wrong in (computer_unit_scope("generated"), SCOPE.upper(), SCOPE[:-1], SCOPE + "g"):
        assert not is_eval_computer_scope(wrong)


def _host(tmp_path):
    host = Host(tmp_path, sandbox=False)
    host._install("sbx", _SBX.replace("nora-computer", BOX).replace(
        'case "$1" in', '''case "$1" in
  stop) echo stopped > "$STUB_DIR/sandbox"; exit 0 ;;
  exec)
      if [[ "$*" == */proc/sys/kernel/random/boot_id ]]; then echo generated-boot; exit 0; fi ;;
esac
case "$1" in'''))
    host._install("systemctl", '''#!/bin/bash
[ "$1" = --user ] && [[ "$3" == nora-computer-scope@*.service ]] || exit 7
echo "systemctl $2 $3" >> "$STUB_DIR/calls.log"
case "$2" in
    start) touch "$STUB_DIR/service" ;;
    stop) rm -f "$STUB_DIR/service" ;;
    disable) [ ! -e "$STUB_DIR/service" ] ;;
    *) exit 7 ;;
esac
''')
    host._install("curl", '''#!/bin/bash
[[ "$*" == *"Bearer tok-test"* && "${@: -1}" == */v1/identity ]] || exit 7
echo 'curl identity' >> "$STUB_DIR/calls.log"
[ -f "$STUB_DIR/service" ] || exit 7
printf '{"scope":"%s","instance":"generated-boot"}\\n' "$STUB_SCOPE"
''')
    return host


def _up(host):
    result = host.run("scope", "eval-up", SCOPE, STUB_SCOPE=SCOPE)
    assert result.returncode == 0, result.stderr
    return host.state_dir / "scope-endpoints" / f"{SCOPE}.json"


def test_up_publishes_readiness_and_refuses_another_scope(tmp_path):
    host = _host(tmp_path)
    record = _up(host)
    assert json.loads(record.read_text())["instance"] == "generated-boot"
    calls = host.calls()
    assert next(i for i, c in enumerate(calls) if c.startswith("sbx run ")) < (
        next(i for i, c in enumerate(calls) if c.startswith("systemctl start "))
    ) < calls.index("curl identity")
    second = "e7a1c0de" + "f" * 24
    refused = host.run("scope", "eval-up", second, STUB_SCOPE=second)
    assert refused.returncode == 4
    assert host.calls() == calls


def test_up_refuses_when_observed_identity_cannot_be_published(tmp_path):
    host = _host(tmp_path)
    host._install("python3", f'''#!/bin/bash
if [[ "$1" = "-" && "$#" = 4 && "$3" = "generated-boot" ]]; then exit 7; fi
exec "{sys.executable}" "$@"
''')
    result = host.run("scope", "eval-up", SCOPE, STUB_SCOPE=SCOPE)
    assert "curl identity" in host.calls()
    assert result.returncode == 5, result.stderr
    record = host.state_dir / "scope-endpoints" / f"{SCOPE}.json"
    assert json.loads(record.read_text())["instance"] == ""


def test_destroy_stops_and_disables_then_removes_eval_scope(tmp_path):
    host = _host(tmp_path)
    record = _up(host)
    workspace = host.state_dir / f"unused-workspace-nora-computer-{BOX}"
    intent = host.state_dir / f"scope-owned-{SCOPE}"
    intent.write_text(f"{BOX} generated-boot\n")
    assert workspace.is_dir() and record.exists()
    result = host.run("scope", "destroy", SCOPE)
    assert result.returncode == 0, result.stderr
    calls = host.calls()
    unit = f"nora-computer-scope@{SCOPE}.service"
    assert calls.index(f"systemctl stop {unit}") < calls.index(f"systemctl disable {unit}") < (
        calls.index(f"sbx stop {BOX}")
    ) < calls.index(f"sbx rm --force {BOX}")
    assert not host.sandbox_exists()
    assert not workspace.exists() and not record.exists() and not intent.exists()


def test_destroy_refuses_production_scope_before_touching_host(tmp_path):
    host = _host(tmp_path)
    refused = host.run("scope", "destroy", computer_unit_scope("generated"))
    assert refused.returncode == 2
    assert host.calls() == []
