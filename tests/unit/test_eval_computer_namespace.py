from __future__ import annotations

import json
import sys

from evals.computer_scope import new_eval_computer_scope
from nora.domain.computer import computer_unit_scope, is_eval_computer_scope
from nora.subject.computer_manifest import ComputerManifest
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


def _host(tmp_path, scope=SCOPE):
    host = Host(tmp_path, sandbox=False)
    box = "nora-computer-" + scope[:12]
    host._install("sbx", _SBX.replace("nora-computer", box).replace(
        'case "$1" in', '''case "$1" in
  stop) echo stopped > "$STUB_DIR/sandbox"; exit 0 ;;
  exec)
      if [[ "$*" == *" -e COMPUTERD_EVAL_REQUEST_TOKEN "* ]]; then
          [[ "${COMPUTERD_EVAL_REQUEST_TOKEN:-}" =~ ^[0-9a-f]{64}$ ]] || exit 7
          [[ "${COMPUTERD_EVAL_BROWSER_TOKEN:-}" =~ ^[0-9a-f]{64}$ ]] || exit 7
          [[ "$COMPUTERD_EVAL_BROWSER_TOKEN" != "$COMPUTERD_EVAL_REQUEST_TOKEN" ]] || exit 7
      fi
      if [[ "$*" == *"chmod 644 /etc/nora-eval-ca.pem" ]]; then exit 0; fi
      if [[ "$*" == */proc/sys/kernel/random/boot_id ]]; then echo generated-boot; exit 0; fi ;;
  cp) [ -f "$2" ] && [[ "$3" == *:/etc/nora-eval-ca.pem ]]; exit $? ;;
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


def _manifest(host, monkeypatch):
    monkeypatch.setenv("NORA_COMPUTER_STATE_DIR", str(host.state_dir))
    return ComputerManifest.create(SCOPE)


def _up(host, monkeypatch):
    _manifest(host, monkeypatch)
    result = host.run("scope", "eval-up", SCOPE, STUB_SCOPE=SCOPE)
    assert result.returncode == 0, result.stderr
    return host.state_dir / "scope-endpoints" / f"{SCOPE}.json"


def test_up_publishes_readiness_and_refuses_another_scope(tmp_path, monkeypatch):
    host = _host(tmp_path)
    record = _up(host, monkeypatch)
    assert json.loads(record.read_text())["instance"] == "generated-boot"
    calls = host.calls()
    assert next(i for i, c in enumerate(calls) if c.startswith("sbx run ")) < (
        next(i for i, c in enumerate(calls) if c.startswith("systemctl start "))
    ) < calls.index("curl identity")
    second = "e7a1c0de" + "f" * 24
    ComputerManifest.create(second)
    refused = host.run("scope", "eval-up", second, STUB_SCOPE=second)
    assert refused.returncode == 4
    assert host.calls() == calls


def test_up_refuses_when_observed_identity_cannot_be_published(tmp_path, monkeypatch):
    host = _host(tmp_path)
    _manifest(host, monkeypatch)
    host._install("python3", f'''#!/bin/bash
if [[ "$1" = "-" && "$#" = 4 && "$3" = "generated-boot" ]]; then exit 7; fi
exec "{sys.executable}" "$@"
''')
    result = host.run("scope", "eval-up", SCOPE, STUB_SCOPE=SCOPE)
    assert "curl identity" in host.calls()
    assert result.returncode == 5, result.stderr
    record = host.state_dir / "scope-endpoints" / f"{SCOPE}.json"
    assert json.loads(record.read_text())["instance"] == ""


def test_destroy_stops_and_disables_then_removes_eval_scope(tmp_path, monkeypatch):
    host = _host(tmp_path)
    record = _up(host, monkeypatch)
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


def test_eval_policy_allows_only_the_manifest_proxy(tmp_path, monkeypatch):
    host = _host(tmp_path)
    _up(host, monkeypatch)
    manifest = ComputerManifest.read(SCOPE)
    endpoint = f"host.docker.internal:{manifest.port}"
    assert host.allow_calls() == [f"policy allow network --sandbox {BOX} {endpoint}"]
    assert host.deny_calls() == []
    assert f"policy check network --sandbox {BOX} example.com:443" in host.sbx_calls()


def test_eval_policy_refuses_an_existing_wildcard(tmp_path, monkeypatch):
    host = _host(tmp_path)
    _manifest(host, monkeypatch)
    (host.dir / "allowed").write_text("**\n")
    result = host.run("scope", "eval-up", SCOPE, STUB_SCOPE=SCOPE)
    assert result.returncode == 4, result.stderr
    assert not (host.dir / "service").exists()


def test_eval_scope_serve_passes_proxy_and_ca(tmp_path, monkeypatch):
    host = _host(tmp_path)
    _up(host, monkeypatch)
    manifest = ComputerManifest.read(SCOPE)
    spki = json.loads((manifest.directory / "proxy.json").read_text())["spki"]
    result = host.run("scope", "serve", SCOPE)
    assert result.returncode == 0, result.stderr
    proxy = f"http://host.docker.internal:{manifest.port}"
    assert host.sbx_calls("cp") == [f"cp {manifest.ca_path} {BOX}:/etc/nora-eval-ca.pem"]
    assert host.sbx_calls("exec -u root -e") == [
        f"exec -u root -e COMPUTERD_TOKEN -e COMPUTERD_SCOPE={SCOPE} "
        f"-e http_proxy={proxy} -e https_proxy={proxy} -e COMPUTERD_EVAL_REQUEST_TOKEN "
        "-e COMPUTERD_EVAL_BROWSER_TOKEN -e no_proxy= -e NO_PROXY= "
        f"-e SSL_CERT_FILE=/etc/nora-eval-ca.pem -e COMPUTERD_EVAL_CA_SPKI={spki} "
        f"{BOX} /opt/computerd/venv/bin/python /opt/computerd/computerd.py "
        "--root /workspace --port 80"
    ]


def test_production_scope_serve_matches_base_policy_and_environment(tmp_path):
    scope = "abababababababababababababababab"
    host = _host(tmp_path, scope)
    for verb in ("provision", "serve"):
        result = host.run("scope", verb, scope)
        assert result.returncode == 0, result.stderr
    # Captured from the S7c-1 head's provision and serve commands.
    assert host.deny_calls() + host.allow_calls() + host.sbx_calls("exec -u root -e") == [
        "policy deny network --sandbox nora-computer-abababababab 10.0.0.0/8",
        "policy deny network --sandbox nora-computer-abababababab 172.16.0.0/12",
        "policy deny network --sandbox nora-computer-abababababab 192.168.0.0/16",
        "policy deny network --sandbox nora-computer-abababababab 127.0.0.0/8",
        "policy deny network --sandbox nora-computer-abababababab 100.64.0.0/10",
        "policy deny network --sandbox nora-computer-abababababab 169.254.0.0/16",
        "policy allow network --sandbox nora-computer-abababababab **",
        "exec -u root -e COMPUTERD_TOKEN -e COMPUTERD_SCOPE=abababababababababababababababab "
        "nora-computer-abababababab /opt/computerd/venv/bin/python /opt/computerd/computerd.py "
        "--root /workspace --port 80",
    ]
