"""The host environment wrapper may change directories before launching an eval."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCH = ROOT / "scripts" / "eval_checkout.sh"


def test_eval_uses_selected_checkout_after_environment_setup(tmp_path):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    result = subprocess.run(  # noqa: S603 -- repository launcher and fixed test commands
        [LAUNCH, ROOT, head, "bash", "-c", 'pwd; printf "%s" "$1"', "_", "case one"],
        cwd=tmp_path, capture_output=True, text=True, check=True,
    )
    assert result.stdout == f"{ROOT}\ncase one"


def test_eval_refuses_a_changed_head_before_dispatch(tmp_path):
    result = subprocess.run(  # noqa: S603 -- repository launcher and fixed test commands
        [LAUNCH, ROOT, "0" * 40, "touch", tmp_path / "dispatched"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert "checkout" in result.stderr
    assert not (tmp_path / "dispatched").exists()
