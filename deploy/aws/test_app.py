"""What the written template says, read from the file an installer deploys."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BUCKET = {"Ref": "FILES"}
BUCKET_ARN = {"Fn::GetAtt": ["FILES", "Arn"]}
IN_THE_BUCKET = {"Fn::Join": ["", [BUCKET_ARN, "/*"]]}


@pytest.fixture(scope="module")
def written(tmp_path_factory) -> Path:
    """The folder `app.py` writes, with nothing of AWS in its environment."""
    there = tmp_path_factory.mktemp("written")
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env |= {"AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}
    env["CDK_CONTEXT_JSON"] = '{"aws:cdk:version-reporting": true}'  # as the CDK command passes it
    app = Path(__file__).with_name("app.py")
    subprocess.run([sys.executable, app], cwd=there, env=env, check=True)
    return there / "cdk.out"


@pytest.fixture(scope="module")
def template(written) -> dict:
    """The template, with the bucket's generated id read as FILES."""
    text = (written / "Nora.template.json").read_text()
    [bucket] = [name for name, made in json.loads(text)["Resources"].items()
                if made["Type"] == "AWS::S3::Bucket"]
    return json.loads(text.replace(f'"{bucket}"', '"FILES"'))


def _only(template: dict, kind: str, starts: str = "") -> dict:
    [made] = [made for name, made in template["Resources"].items()
              if made["Type"] == kind and name.startswith(starts)]
    return made


def test_the_template_stands_alone(written, template):
    assert set(template) == {"Resources", "Outputs"}  # no parameter, rule or condition
    assert sorted(made["Type"] for made in template["Resources"].values()) == [
        "AWS::IAM::ManagedPolicy", "AWS::IAM::ManagedPolicy",
        "AWS::S3::Bucket", "AWS::S3::BucketPolicy"]
    stack = json.loads((written / "manifest.json").read_text())["artifacts"]["Nora"]["properties"]
    assert not {"requiresBootstrapStackVersion", "stackTemplateAssetObjectUrl",
                "assumeRoleArn", "cloudFormationExecutionRoleArn"} & set(stack)
    assert not list(written.glob("*asset*"))


def test_public_access_is_blocked(template):
    assert _only(template, "AWS::S3::Bucket")["Properties"]["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True, "BlockPublicPolicy": True,
        "IgnorePublicAcls": True, "RestrictPublicBuckets": True}


def test_requests_without_tls_are_denied(template):
    policy = _only(template, "AWS::S3::BucketPolicy")["Properties"]
    assert policy["Bucket"] == BUCKET
    assert policy["PolicyDocument"]["Statement"] == [{
        "Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "s3:*",
        "Resource": [BUCKET_ARN, IN_THE_BUCKET],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]


@pytest.mark.parametrize("kind", ["AWS::S3::Bucket", "AWS::S3::BucketPolicy"])
def test_the_bucket_and_its_rule_stay_when_the_stack_is_deleted(template, kind):
    made = _only(template, kind)
    assert (made["DeletionPolicy"], made["UpdateReplacePolicy"]) == ("Retain", "Retain")


@pytest.mark.parametrize(("policy", "on_the_bucket", "on_a_file"), [
    ("FilesWrite", ["s3:ListBucket", "s3:ListBucketMultipartUploads"],
     ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]),
    ("FilesDoor", "s3:ListBucket",
     ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"]),
])
def test_a_policy_grants_what_the_guide_names_here_only(
    template, policy, on_the_bucket, on_a_file,
):
    here = {"StringEquals": {"aws:ResourceAccount": {"Ref": "AWS::AccountId"}}}
    made = _only(template, "AWS::IAM::ManagedPolicy", policy)
    assert made["Properties"]["PolicyDocument"]["Statement"] == [
        {"Effect": "Allow", "Action": on_the_bucket, "Resource": BUCKET_ARN, "Condition": here},
        {"Effect": "Allow", "Action": on_a_file, "Resource": IN_THE_BUCKET, "Condition": here}]


def test_the_outputs_are_the_config_and_each_policy(template):
    outputs = {name: output["Value"] for name, output in template["Outputs"].items()}
    policies = {name: made for name, made in template["Resources"].items()
                if made["Type"] == "AWS::IAM::ManagedPolicy"}
    assert set(outputs) == {"ConfigToml", "WritePolicy", "DoorPolicy"}
    assert outputs["ConfigToml"] == {"Fn::Join": ["", [
        '[media.rustfs]\nenabled = true\nregion = "', {"Ref": "AWS::Region"},
        '"\nbucket = "', BUCKET, '"\n']]}
    for output, starts in (("WritePolicy", "FilesWrite"), ("DoorPolicy", "FilesDoor")):
        assert outputs[output]["Ref"] in policies and outputs[output]["Ref"].startswith(starts)
