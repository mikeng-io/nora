"""The template an installer deploys, as `app.py` writes it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def written(tmp_path_factory) -> Path:
    """The folder `app.py` writes, with nothing of AWS in its environment."""
    there = tmp_path_factory.mktemp("written")
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env |= {"AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}
    env["CDK_CONTEXT_JSON"] = '{"aws:cdk:version-reporting": true}'  # as the CDK command passes it
    app = Path(__file__).with_name("app.py")
    subprocess.run([sys.executable, app], cwd=there, env=env, check=True)
    return there / "cdk.out"


@pytest.fixture(scope="session")
def template(written) -> dict:
    """The template, with the bucket's generated id read as FILES."""
    text = (written / "Nora.template.json").read_text()
    [bucket] = [name for name, made in json.loads(text)["Resources"].items()
                if made["Type"] == "AWS::S3::Bucket"]
    return json.loads(text.replace(f'"{bucket}"', '"FILES"'))


@pytest.fixture(scope="session")
def containers(template) -> dict:
    [task] = [made for made in template["Resources"].values()
              if made["Type"] == "AWS::ECS::TaskDefinition"]
    return {made["Name"]: made for made in task["Properties"]["ContainerDefinitions"]}
