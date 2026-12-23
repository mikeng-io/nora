"""Files in an S3 bucket reached as this process's own role: where the requests go, who signs
them, and what the start says when the bucket cannot be used."""

from __future__ import annotations

import base64
import logging
from typing import Any

import boto3
import pytest
from pydantic import ValidationError

from nora.app.composition_media import _build_media_custody
from nora.app.file_store import files_client
from nora.app.startup import StartupError
from nora.config import RustfsBlobConfig
from nora.domain.media import MediaRef
from nora.ingest.stages import media as media_stage
from nora.obs.metrics import Metrics
from nora.platform.registry import MediaSourceRegistry
from nora.testing import FakeMediaObjectStore, FakeMediaSource
from tests.builders import override_config
from tests.unit.s3_wire import BUCKET, HOST, REGION, SECRET, TOKEN, FakeAws, made_up_role
from tests.unit.test_bedrock_connection import logged
from tests.unit.test_media_custody import JPEG, _msg

__all__ = ["logged"]

ELSEWHERE = "http://elsewhere.invalid"


@pytest.fixture
def aws(monkeypatch, tmp_path) -> FakeAws:
    monkeypatch.setenv("FILES_KEY_TEST", base64.b64encode(bytes(range(32))).decode())
    return made_up_role(monkeypatch, tmp_path)


@pytest.fixture
def by_role(example_config, tmp_path) -> Any:
    return override_config(example_config, {
        "store.data_dir": tmp_path / "data", "media.encryption_key_env": "FILES_KEY_TEST",
        "media.rustfs": RustfsBlobConfig(enabled=True, region=REGION, bucket=BUCKET)})


# ---- the settings ------------------------------------------------------------------------


@pytest.mark.parametrize(("said", "missing"), [
    ({"bucket": BUCKET}, "without enabled"),
    ({"enabled": True}, "without bucket"),
    ({"enabled": True, "bucket": ""}, "without bucket"),
    ({"enabled": True, "bucket": BUCKET, "endpoint": "http://rustfs:9000"}, "two stores"),
])
def test_a_region_half_set_is_refused_by_name(said, missing):
    with pytest.raises(ValidationError, match=missing):
        RustfsBlobConfig(region=REGION, **said)


def test_without_a_region_the_client_is_made_from_the_key_as_before(
        example_config, monkeypatch, tmp_path):
    made_up_role(monkeypatch, tmp_path)
    monkeypatch.setenv("RUSTFS_ROOT_USER", "generated-user")
    monkeypatch.setenv("RUSTFS_ROOT_PASSWORD", "generated-password")
    cfg = override_config(example_config, {
        "media.rustfs": RustfsBlobConfig(enabled=True, endpoint="http://rustfs:9000")})
    made = files_client(cfg)
    before = boto3.client(
        "s3", endpoint_url="http://rustfs:9000", aws_access_key_id="generated-user",
        aws_secret_access_key="generated-password")  # noqa: S106

    def _shape(client: Any) -> tuple[Any, ...]:
        config = {name: value for name, value in vars(client.meta.config).items()
                  if name != "_user_provided_options"}
        return client.meta.endpoint_url, config, client._get_credentials().access_key

    assert _shape(made) == _shape(before)


# ---- where requests go, and who signs them -----------------------------------------------


def test_requests_go_to_the_regions_address_signed_by_the_role(aws, by_role):
    files_client(by_role).head_bucket(Bucket=BUCKET)
    [sent] = aws.sent
    assert sent.url == f"https://{HOST}/"
    assert "Credential=ROLE1/" in sent.headers["authorization"]
    assert f"/{REGION}/s3/aws4_request" in sent.headers["authorization"]
    assert sent.headers["x-amz-security-token"] == TOKEN


def test_credentials_are_asked_for_again_when_they_end(aws, by_role):
    # The first are given while the client is made; those of a minute end before the next use.
    aws.credentials = [60.0, 60.0, 3600.0]
    s3 = files_client(by_role)
    for _ in range(3):
        s3.head_bucket(Bucket=BUCKET)
    signers = [sent.headers["authorization"].split("Credential=")[1].split("/")[0]
               for sent in aws.sent]
    assert signers == ["ROLE2", "ROLE3", "ROLE3"], "the last are still good, so they are kept"


@pytest.mark.parametrize("env", [
    {"AWS_ENDPOINT_URL": ELSEWHERE}, {"AWS_ENDPOINT_URL_S3": ELSEWHERE},
    {"HTTPS_PROXY": ELSEWHERE}, {"ALL_PROXY": ELSEWHERE},
    {"AWS_USE_FIPS_ENDPOINT": "true"}, {"AWS_USE_DUALSTACK_ENDPOINT": "true"},
], ids=lambda env: next(iter(env)))
def test_the_environment_sends_no_file_elsewhere(aws, by_role, monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    files_client(by_role).put_object(Bucket=BUCKET, Key="k", Body=b"sealed")
    [sent] = aws.sent
    assert (sent.url, sent.proxy) == (f"https://{HOST}/k", None)


@pytest.mark.parametrize("says", [
    f"endpoint_url = {ELSEWHERE}",
    f"services = s\n[services s]\ns3 =\n  endpoint_url = {ELSEWHERE}",
    "region = eu-west-1",
    "s3 =\n  use_accelerate_endpoint = true",
    "s3 =\n  use_dualstack_endpoint = true",
])
def test_a_profile_sends_no_file_elsewhere(aws, by_role, monkeypatch, tmp_path, says):
    (tmp_path / "aws-config").write_text(f"[profile chosen]\n{says}\n")
    monkeypatch.setenv("AWS_PROFILE", "chosen")
    files_client(by_role).put_object(Bucket=BUCKET, Key="k", Body=b"sealed")
    assert [sent.url for sent in aws.sent] == [f"https://{HOST}/k"]


def test_the_first_region_is_reached_at_its_own_address_too(aws, by_role, monkeypatch):
    monkeypatch.setenv("AWS_S3_US_EAST_1_REGIONAL_ENDPOINT", "legacy")
    cfg = override_config(by_role, {"media.rustfs.region": "us-east-1"})
    files_client(cfg).put_object(Bucket=BUCKET, Key="k", Body=b"sealed")
    assert [sent.url for sent in aws.sent] == [f"https://{BUCKET}.s3.us-east-1.amazonaws.com/k"]


# ---- the start ---------------------------------------------------------------------------


async def test_the_start_asks_for_the_bucket_and_makes_none(aws, by_role, tmp_path):
    _, blobs = await _build_media_custody(by_role)
    assert [sent.method for sent in aws.sent] == ["HEAD"]
    key = await blobs.put(data=b"a picture")
    assert await blobs.get(key=key) == b"a picture"
    assert b"a picture" not in aws.objects[key]
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(("state", "reason"), [
    ({"exists": False}, "does not exist"),
    ({"refuses": True}, "refuses this process's role"),
    ({"region": "eu-west-1"}, "is in eu-west-1"),
    ({"away": True}, r"no answer \(EndpointConnectionError\)"),
])
async def test_a_bucket_that_cannot_be_used_stops_the_start(
        aws, by_role, tmp_path, state, reason):
    for name, value in state.items():
        setattr(aws, name, value)
    with pytest.raises(StartupError, match=reason) as stopped:
        await _build_media_custody(by_role)
    assert BUCKET in str(stopped.value) and stopped.value.__context__ is None
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(("name", "says"), [
    ("BOTO_CONFIG", "[Credentials]\naws_access_key_id = LEFTOVER\naws_secret_access_key = old\n"),
    ("AWS_CREDENTIAL_FILE", "AWSAccessKeyId=LEFTOVER\nAWSSecretKey=old\n"),
])
def test_a_key_file_left_by_an_older_tool_is_not_signed_in_with(
        aws, by_role, monkeypatch, tmp_path, name, says):
    left = tmp_path / "left-over"
    left.write_text(says)
    monkeypatch.setenv(name, str(left))
    files_client(by_role).head_bucket(Bucket=BUCKET)
    assert "Credential=ROLE1/" in aws.sent[-1].headers["authorization"]


async def test_no_sign_in_stops_the_start(aws, by_role, monkeypatch, tmp_path):
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    with pytest.raises(StartupError, match="cannot sign in to AWS"):
        await _build_media_custody(by_role)
    assert aws.sent == [] and not (tmp_path / "data").exists()


@pytest.mark.parametrize("key", ["", "not a key"])
async def test_no_media_key_stops_the_start(aws, by_role, monkeypatch, tmp_path, key):
    monkeypatch.setenv("FILES_KEY_TEST", key)
    with pytest.raises(StartupError, match="FILES_KEY_TEST"):
        await _build_media_custody(by_role)
    assert not (tmp_path / "data").exists()


# ---- while she runs ----------------------------------------------------------------------


async def _arrives(blobs: Any, metrics: Metrics) -> tuple[Any, FakeMediaObjectStore]:
    """A picture in a message, through the stage that records what is held."""
    index = FakeMediaObjectStore()
    out = await media_stage.run(
        message=_msg(body="[image]", refs=(MediaRef(platform_id="a", media_type="image/jpeg"),)),
        sources=MediaSourceRegistry([FakeMediaSource({"a": JPEG})]),
        blobs=blobs, media_store=index, metrics=metrics)
    return out, index


async def test_a_picture_that_arrives_while_the_store_is_away_is_not_recorded_as_held(
        aws, by_role, tmp_path):
    _, blobs = await _build_media_custody(by_role)
    metrics = Metrics()
    aws.away = True
    out, index = await _arrives(blobs, metrics)
    assert (out.body, out.media_blobs, index.objs) == ("[image]", (), {})
    assert metrics.get("nora_media_custody_total", status="store_failed") == 1
    assert not (tmp_path / "data").exists()

    aws.away = False
    out, index = await _arrives(blobs, metrics)
    [held] = out.media_blobs
    assert list(index.objs) == [held.sha256]
    assert await blobs.get(key=held.sha256) == JPEG


@pytest.mark.parametrize("fails", ["at the start", "later"])
async def test_no_log_shows_a_credential(aws, by_role, logged, fails):
    out = logged("DEBUG")
    if fails == "at the start":
        aws.token = TOKEN + "\n"
        with pytest.raises(StartupError, match="HTTPClientError") as stopped:
            await _build_media_custody(by_role)
        logging.getLogger("nora.test").error("stopped", exc_info=stopped.value)
        assert "cannot be used" in out.getvalue()
    else:
        _, blobs = await _build_media_custody(by_role)
        aws.refuses = True
        await _arrives(blobs, Metrics())
        assert "blob store refused" in out.getvalue()
    assert SECRET not in out.getvalue() and TOKEN not in out.getvalue()
