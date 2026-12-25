"""What `deploy/aws/start.py` puts into an installer's config.toml still means something to Nora."""

import runpy
import tomllib
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
import tomlkit

from nora.config import load

ROOT = Path(__file__).resolve().parents[2]
QUEUE = "arn:aws:sqs:ap-southeast-1:000000000000:made-up.fifo"
COMPUTER = ("arn:aws:bedrock-agentcore:ap-southeast-1:000000000000:"
            "code-interpreter-custom/made_up-0000000000")


@pytest.mark.parametrize("computer", ["", COMPUTER])
def test_noras_own_settings_take_every_value_the_function_puts_in(
    example_config_path, monkeypatch, computer
):
    """The example with those values, read as Nora reads it. She refuses a name she does not know,
    so a setting that is renamed or moved fails here and not at an installer's first start. The
    installer has turned the computer on, and one function alone is told of it."""
    monkeypatch.delenv("COMPUTER", raising=False)
    if computer:
        monkeypatch.setenv("COMPUTER", computer)
    for name, value in {
        "AWS_REGION": "ap-southeast-1", "BUCKET": "made-up-bucket", "QUEUE": QUEUE,
        "SCHEDULE_ROLE": "arn:aws:iam::000000000000:role/made-up", "SPANS": "made-up-spans",
        "SIGN_IN": "https://madeup.execute-api.ap-southeast-1.amazonaws.com",
        "PORTAL": "https://madeup.cloudfront.net",
        "OMNIROUTE_API_KEY": "made-up", "MEDIA_ENCRYPTION_KEY": "made-up",
    }.items():
        monkeypatch.setenv(name, value)
    start = runpy.run_path(str(ROOT / "deploy/aws/start.py"))
    config = tomllib.loads(example_config_path.read_text())
    config["computer"]["enabled"] = True
    start["_put"](config, start["settings"]())
    example_config_path.write_text(tomlkit.dumps(config))

    cfg = load(example_config_path)
    assert cfg.obs.tracing.aws_log_group == "made-up-spans"
    assert cfg.work_queue.queue == QUEUE
    assert cfg.api.public.portal_origin == "https://madeup.cloudfront.net"
    assert cfg.identity.backend == "managed" and cfg.media.rustfs.bucket == "made-up-bucket"
    assert (cfg.computer.enabled, cfg.computer.code_interpreter.arn) == (bool(computer), computer)


def test_the_function_that_is_not_told_the_web_apps_address_reads_it_by_the_name_it_is_given(
    monkeypatch,
):
    held = {"web-app-NoraTest": "https://madeup.cloudfront.net"}
    monkeypatch.setattr(boto3, "client", {"ssm": SimpleNamespace(
        get_parameter=lambda Name: {"Parameter": {"Value": held[Name]}})}.__getitem__)
    portal_origin = runpy.run_path(str(ROOT / "deploy/aws/start.py"))["portal_origin"]
    monkeypatch.delenv("PORTAL", raising=False)
    monkeypatch.setenv("PORTAL_NAME", "web-app-NoraTest")
    assert portal_origin() == "https://madeup.cloudfront.net"
    monkeypatch.setenv("PORTAL_NAME", "web-app-Nora")
    with pytest.raises(KeyError):
        portal_origin()
