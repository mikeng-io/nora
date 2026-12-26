"""What `make aws-up`, `aws-down` and `aws-status` do to an account, which is made up here."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import deploy
from made_up_aws import ACCOUNT, API, PASSWORD, REGION, REGISTRY, Account, Refused, Tools

ADDRESS = "postgresql://owner:made-up-password@db.test/nora?sslmode=require"
NEWER = ADDRESS.replace("made-up", "newer")
KEY = "bWFkZS11cC1rZXk="
FILES = {
    "config.toml": f'# mine\n\n[providers.aws]\napi = "bedrock-converse"\nregion = "{REGION}"\n',
    "identity.toml": "", "policy.toml": 'default = "deny"\n',
    "secret.toml": f'[credentials]\nMEDIA_ENCRYPTION_KEY = "{KEY}"\nTOKEN = "made-up-token"\n'}


class Desk:
    """Somebody at a terminal: the folder with the four files, and the commands."""

    def __init__(self, folder: Path, account: Account, tools: Tools, template: str) -> None:
        self.folder, self.aws, self.tools, self.template = folder, account, tools, template
        for name, text in FILES.items():
            (folder / name).write_text(text)

    def make(self, command: str, monkeypatch: pytest.MonkeyPatch, **given: str) -> None:
        with monkeypatch.context() as env:
            for name, value in {"FILES": str(self.folder), "REGION": REGION, **given}.items():
                env.setenv(name, value)
            deploy.main(command, self.aws.session, lambda: self.template)


@pytest.fixture
def desk(tmp_path, written, monkeypatch) -> Desk:
    for name in ("REGION", "STACK", "MODE", "DOMAIN", "DELETE_DATA", "NORA_IMAGE", "PORTAL_IMAGE",
                 "DATABASE_URL", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    bin_, folder = tmp_path / "bin", tmp_path / "files"
    bin_.mkdir()
    folder.mkdir()
    # All is done at once here, so a command that waits for AWS waits for what never comes.
    monkeypatch.setattr("botocore.waiter.time.sleep", lambda _: pytest.fail("it waits"))
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    tools = Tools(bin_, sys.executable)
    return Desk(folder, Account(tools.pushed), tools, (written / "Nora.template.json").read_text())


@pytest.fixture
def make(desk, monkeypatch):
    def command(which: str, **given: str) -> None:
        if which == "up":
            given = {"DATABASE_ADDRESS": ADDRESS, **given}
        desk.make(which, monkeypatch, **given)
    return command


def _values(desk: Desk) -> dict[str, str]:
    return {each["ParameterKey"]: each["ParameterValue"]
            for each in desk.aws.stacks[-1]["Parameters"]}


def test_the_first_up_makes_everything_in_order_and_says_what_is_left(desk, make, capsys):
    make("up")
    assert [name for name, _ in desk.aws.changes] == [
        "create_repository", "put_lifecycle_policy", "create_secret", "create_stack"]
    [image] = desk.tools.pushed()
    assert _values(desk) == {
        "DatabaseAddress": ADDRESS, "ImageUri": image, "FilesVersion": f"{1:032d}", "Mode": "live",
        "ComputerZone": "", "Domain": "", "Certificate": "",
        "NoraFiles": f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:nora-files-madeup"}
    held = json.loads(desk.aws.secrets["nora-files"]["versions"][0])
    assert held["config.toml"] == FILES["config.toml"].removeprefix("# mine\n\n")
    assert list(held) == list(FILES)
    assert len(desk.tools.calls("docker", "build")) == 3
    # The checks first, and the people last, with the addresses that the stack gave.
    check, plan, apply = desk.tools.calls("uv")
    assert check["argv"][-3:] == ["deploy/aws/check_files.py", str(desk.folder), REGION]
    assert "plan" in plan["argv"] and "DATABASE_URL" not in plan["env"]
    assert "apply" in apply["argv"] and f"{API}/kratos-admin" in apply["argv"]
    assert apply["env"]["DATABASE_URL"] == (
        "postgresql+asyncpg://owner:made-up-password@db.test/nora?sslmode=verify-full")
    said = capsys.readouterr().out
    assert said.index(ACCOUNT) < said.index(REGION) < said.index("from here on AWS is changed")
    assert "https://made-up.cloudfront.net/self-service/methods/oidc/callback" in said
    assert "https://events.lambda-url.on.aws/telegram" in said
    assert "CNAME" not in said and "passkey is lost" not in said


def test_a_second_up_changes_nothing_and_asks_for_no_address(desk, make, capsys):
    make("up")
    desk.aws.changes.clear()
    built = len(desk.tools.calls("docker"))
    make("up", DATABASE_ADDRESS="")
    assert desk.aws.changes == []
    assert len(desk.tools.calls("docker")) == built
    assert "Stack: unchanged." in capsys.readouterr().out


def test_her_computer_is_made_where_the_files_switch_it_on_and_goes_when_they_do_not(desk, make):
    config = desk.folder / "config.toml"
    for enabled, zone in (("true", "apse1-az1"), ("false", "")):
        config.write_text(f"{FILES['config.toml']}[computer]\nenabled = {enabled}\n")
        make("up")
        assert _values(desk)["ComputerZone"] == zone
    asked = json.loads(desk.template)["Parameters"]["ComputerZone"]["AllowedPattern"]
    assert all(re.fullmatch(asked, zone) for zone in ("", *deploy.COMPUTER_ZONES.values()))


ON = f"{FILES['config.toml']}[computer]\nenabled = true\n"


@pytest.mark.parametrize("mode", ["live", "test"])
def test_her_computers_network_stays_until_aws_lets_go_of_it(desk, make, capsys, mode):
    (desk.folder / "config.toml").write_text(ON)
    make("up", MODE=mode)
    [name] = desk.aws.networks
    others = desk.aws.networks["vpc-0a"] = {
        "tags": {"Name": "Nora computer"}, "subnets": [], "groups": ["sg-0a"], "held": False}
    capsys.readouterr()
    make("down")
    said = capsys.readouterr().out
    assert f"AWS still holds {name}," in said and "costs nothing" in said
    assert desk.aws.stacks[-1]["StackStatus"] == "DELETE_COMPLETE"
    assert desk.aws.networks[name]["subnets"] and bool(desk.aws.buckets) == (mode == "live")
    make("status")
    assert f"{name}: `make aws-down` deletes it" in capsys.readouterr().out
    desk.aws.networks[name]["held"] = False
    make("down")
    assert "AWS still holds" not in capsys.readouterr().out
    assert desk.aws.networks == {"vpc-0a": others}


def test_a_new_stack_begins_beside_a_network_that_is_held_and_deletes_one_that_is_not(desk, make):
    (desk.folder / "config.toml").write_text(ON)
    desk.aws.fails = [("Schema", "no such database")]
    with pytest.raises(SystemExit):
        make("up")
    [first] = desk.aws.networks
    make("up")
    assert desk.aws.stacks[-1]["StackStatus"] == "CREATE_COMPLETE"
    [_, second] = desk.aws.networks
    make("down")
    desk.aws.networks[first]["held"] = False
    desk.aws.changes.clear()
    make("up")
    assert first not in desk.aws.networks and second in desk.aws.networks
    changes = [name for name, _ in desk.aws.changes]  # an account may have room for no other
    assert changes.index("delete_vpc") < changes.index("create_stack")


def test_up_deletes_the_networks_that_its_stack_uses_no_more(desk, make, capsys):
    config = desk.folder / "config.toml"
    config.write_text(ON)
    make("up")
    [first] = desk.aws.networks
    config.write_text(FILES["config.toml"])
    capsys.readouterr()
    make("up")
    assert f"AWS still holds {first}," in capsys.readouterr().out
    config.write_text(ON)
    desk.aws.fails = [("Computer", "no such thing")]
    with pytest.raises(SystemExit, match="no such thing"):
        make("up")  # AWS undoes it, but for the network
    capsys.readouterr()
    make("up")
    said = capsys.readouterr().out
    [_, second, third] = desk.aws.networks
    assert said.count(f"AWS still holds {first},") == said.count(f"holds {second},") == 1
    assert third not in said
    desk.aws.networks["vpc-0a"] = {
        "tags": {"Name": "Nora computer", "nora-stack": "NoraTest"}, "subnets": [],
        "groups": ["sg-0a"], "held": False}
    for each in desk.aws.networks.values():  # the one in use, too: AWS would let it go
        each["held"] = False
    make("status")
    said = capsys.readouterr().out
    assert f"{third}: in use," in said and said.count("in use") == 1
    make("up")
    assert list(desk.aws.networks) == [third, "vpc-0a"]


def test_an_account_without_room_for_another_network_is_told_so(desk, make):
    desk.aws.fails = [("Nowhere", "The maximum number of VPCs has been reached.")]
    with pytest.raises(SystemExit, match="room for 5 networks") as stopped:
        make("up")
    assert "DNS record" not in str(stopped.value)


DOMAIN, OTHER = "nora.example.org", "ash.example.org"


def _certificate(desk: Desk, *names: str, region: str = "us-east-1", state: str = "ISSUED",
                 kind: str = "RSA_2048") -> str:
    arn = f"arn:aws:acm:{region}:{ACCOUNT}:certificate/{len(desk.aws.certificates)}"
    desk.aws.certificates[region, arn] = ([*names], state, kind)
    return arn


@pytest.mark.parametrize(("names", "kind"), [
    (["example.org", DOMAIN], "RSA_2048"), (["*.example.org"], "RSA_2048"),
    ([DOMAIN], "EC_prime256v1")])  # which AWS does not name unless it is asked for
def test_a_domain_gets_its_issued_certificate_and_its_record_is_said_last(
    desk, make, capsys, names, kind,
):
    for other in ("a.test", "b.test"):  # so that the right one is on a later page
        _certificate(desk, other)
    arn = _certificate(desk, *names, kind=kind)
    make("up", DOMAIN="Nora.Example.org")
    assert (_values(desk)["Domain"], _values(desk)["Certificate"]) == (DOMAIN, arn)
    said = capsys.readouterr().out
    assert f"CNAME, {DOMAIN} -> made-up.cloudfront.net\n" in said
    assert f"https://{DOMAIN}/self-service/methods/oidc/callback" in said
    assert "passkey is lost" not in said  # there was none before


def test_without_a_certificate_that_fits_up_says_how_to_ask_and_changes_nothing(desk, make):
    _certificate(desk, DOMAIN, region=REGION)
    _certificate(desk, DOMAIN, state="PENDING_VALIDATION")
    _certificate(desk, "example.org", "*.nora.example.org", "*.org")
    with pytest.raises(SystemExit, match="no issued certificate") as stopped:
        make("up", DOMAIN=DOMAIN)
    assert ("aws acm request-certificate --region us-east-1 --validation-method DNS "
            f"--domain-name {DOMAIN}\n") in str(stopped.value)
    assert desk.aws.changes == []


def test_a_later_up_keeps_the_domain_and_the_certificate(desk, make, capsys):
    arn = _certificate(desk, "*.example.org")
    make("up", DOMAIN=DOMAIN)
    newer = _certificate(desk, DOMAIN)
    desk.aws.certificates = dict(reversed(desk.aws.certificates.items()))
    desk.aws.changes.clear()
    capsys.readouterr()
    make("up")
    assert f"CNAME, {DOMAIN} ->" in capsys.readouterr().out
    make("up", DOMAIN=DOMAIN)
    assert desk.aws.changes == []
    del desk.aws.certificates["us-east-1", arn]
    make("up", DOMAIN=DOMAIN)
    assert _values(desk)["Certificate"] == newer
    assert "passkey is lost" not in capsys.readouterr().out


def test_another_domain_says_what_is_lost_first_and_reaches_the_functions(desk, make, capsys):
    """They start from a snapshot that has the old address, until their files have a new version."""
    _certificate(desk, "*.example.org")
    make("up")
    before = "https://made-up.cloudfront.net"
    for number, domain in enumerate((DOMAIN, OTHER), start=2):
        desk.aws.changes.clear()
        capsys.readouterr()
        make("up", DOMAIN=domain)
        said = capsys.readouterr().out
        now = f"https://{domain}"
        assert f"from {before} to {now}. Every passkey is lost" in said
        assert said.index("passkey is lost") < said.index("from here on AWS is changed")
        assert [name for name, _ in desk.aws.changes] == ["put_secret_value", "update_stack"]
        assert _values(desk)["FilesVersion"] == f"{number:032d}"
        before = now


def test_down_leaves_the_certificate_and_says_which_record_to_delete(desk, make, capsys):
    _certificate(desk, DOMAIN)
    make("up", DOMAIN=DOMAIN)
    before = dict(desk.aws.certificates)
    make("down")
    assert desk.aws.certificates == before
    assert f"If the DNS record of {DOMAIN} led to this stack, delete it" in capsys.readouterr().out
    make("up")
    make("down")
    assert "DNS record" not in capsys.readouterr().out


def test_a_record_that_leads_to_another_distribution_is_told_of(desk, make):
    _certificate(desk, DOMAIN)
    desk.aws.fails = [("WebApp", (  # AWS's words, on 26 December 2026
        "Invalid request provided: AWS::CloudFront::Distribution: One or more aliases specified for "
        "the distribution includes an incorrectly configured DNS record that points to another "
        "CloudFront distribution."))]
    with pytest.raises(SystemExit, match="Delete that record, but not the one of the certificate"):
        make("up", DOMAIN=DOMAIN)


def test_the_template_passes_through_a_bucket_of_its_own_and_holds_no_secret(desk, make):
    make("up")
    make("up", DATABASE_ADDRESS=NEWER)
    for calls in (desk.aws.passing[:5], desk.aws.passing[5:]):
        assert [name for name, _ in calls] == [
            "create_bucket", "put_object", "list_object_versions", "delete_objects", "delete_bucket"]
        assert len({ask["Bucket"] for _, ask in calls}) == 1
        assert "ACL" not in calls[0][1]  # AWS makes a bucket closed to the public
        assert calls[0][1]["CreateBucketConfiguration"] == {"LocationConstraint": REGION, "Tags": [
            {"Key": "nora-stack", "Value": "Nora"}, {"Key": "nora-mode", "Value": "live"}]}
        sent = calls[1][1]["Body"].getvalue().decode()
        assert sent == desk.template
        for secret in (ADDRESS, NEWER, "made-up-password", KEY, "made-up-token", PASSWORD):
            assert secret not in sent
    assert [name for name in desk.aws.buckets if "template" in name] == []


@pytest.mark.parametrize("ends", [KeyboardInterrupt, Refused("ValidationError")])
def test_the_templates_bucket_goes_when_up_is_stopped_or_refused(desk, make, monkeypatch, ends):
    def end(**_):
        assert len(desk.aws.buckets) == 1
        raise ends

    monkeypatch.setattr(desk.aws, "create_stack", end)
    with pytest.raises(SystemExit):
        make("up")
    assert desk.aws.buckets == {}


def test_the_first_region_of_aws_is_not_named_to_its_buckets(desk):
    it = deploy.Installation(desk.aws.session("us-east-1"), {})
    with it.sent("{}", {}) as address:
        [bucket] = desk.aws.buckets
        assert address == f"https://s3.amazonaws.com/{bucket}/template.json"
    assert desk.aws.buckets == {}


def test_a_template_that_was_left_is_named_and_goes_with_a_live_stack_too(desk, make, capsys):
    make("up")
    [files] = desk.aws.buckets
    left = "nora-template-0123456789abcdef"  # as when the machine went off
    desk.aws.buckets[left] = {"files": ["template.json"], "tags": {
        "nora-stack": "Nora", "nora-mode": "live"}}
    make("status")
    said = capsys.readouterr().out
    assert f"{left}: `make aws-down` deletes it" in said
    assert f"{files}: `make aws-down` leaves it" in said
    make("down")
    assert list(desk.aws.buckets) == [files]


def test_changed_files_give_a_new_version_and_an_update(desk, make):
    make("up")
    desk.aws.changes.clear()
    (desk.folder / "config.toml").write_text(FILES["config.toml"] + "[heartbeat]\nenabled = true\n")
    make("up")
    assert [name for name, _ in desk.aws.changes] == ["put_secret_value", "update_stack"]
    assert _values(desk)["FilesVersion"] == f"{2:032d}"


def test_a_failure_shows_the_first_reason_and_the_same_command_then_replaces_the_stack(
    desk, make, capsys,
):
    desk.aws.fails = [("Schema", "no such database"), ("Work", "Resource creation cancelled"),
                      ("Events", "Resource creation cancelled")]
    desk.aws.lines = ['{"message": "telegram receiver not started: refused"}'] * 2 + [
        '{"message": "an ordinary line"}']
    with pytest.raises(SystemExit) as stopped:
        make("up")
    assert "Schema: no such database" in str(stopped.value)
    assert "cancelled" not in str(stopped.value)
    assert "Nora-SignInLogF705D151-MADEUP1" in str(stopped.value)
    # AWS's own reason can be only that a function did not start; why is in her log.
    assert str(stopped.value).count("  telegram receiver not started: refused\n") == 1
    assert "an ordinary line" not in str(stopped.value)
    desk.aws.changes.clear()
    make("up")
    assert [name for name, _ in desk.aws.changes] == ["delete_stack", "create_stack"]
    assert [each["StackStatus"] for each in desk.aws.stacks] == [
        "DELETE_COMPLETE", "CREATE_COMPLETE"]


def test_an_update_that_failed_is_tried_again_and_the_stack_stays(desk, make):
    make("up")
    (desk.folder / "config.toml").write_text(FILES["config.toml"] + "[heartbeat]\nenabled = true\n")
    desk.aws.fails = [("Work", "she did not start")]
    with pytest.raises(SystemExit, match="Work: she did not start"):
        make("up")
    desk.aws.fails = [("Events", "another reason"), ("Work", "Resource update cancelled")]
    with pytest.raises(SystemExit, match="Events: another reason"):  # and not the one before
        make("up")
    make("up")
    assert len(desk.aws.stacks) == 1
    assert _values(desk)["FilesVersion"] == f"{2:032d}"


def test_a_new_address_of_the_database_reaches_the_functions_and_the_sign_in_service(desk, make):
    make("up")
    desk.aws.changes.clear()
    make("up", DATABASE_ADDRESS=NEWER)
    assert [name for name, _ in desk.aws.changes] == [
        "put_secret_value", "update_stack", "update_service"]


def test_an_up_that_ended_before_the_sign_in_service_started_anew_is_made_good(
    desk, make, monkeypatch,
):
    make("up")
    with monkeypatch.context() as broken, pytest.raises(SystemExit, match="Stopped here"):
        broken.setattr(desk.aws, "update_service", _interrupt)
        make("up", DATABASE_ADDRESS=NEWER)
    desk.aws.changes.clear()
    make("up", DATABASE_ADDRESS="")
    assert [name for name, _ in desk.aws.changes] == ["update_service"]


def _interrupt(**_):
    raise KeyboardInterrupt


def test_a_sign_in_service_that_fell_back_to_the_old_address_is_not_called_up(desk, make, capsys):
    make("up")
    capsys.readouterr()
    desk.aws.falls_back = True
    with pytest.raises(SystemExit, match="did not start with the database's new address"):
        make("up", DATABASE_ADDRESS=NEWER)
    assert "Nora is up" not in capsys.readouterr().out
    make("up", DATABASE_ADDRESS=NEWER)
    assert "Nora is up" in capsys.readouterr().out


def test_a_handover_from_other_files_is_no_failure_and_is_not_called_finished(desk, make, capsys):
    desk.tools.answer({"handoff.py apply": (2, "refused: different-import")})
    make("up")
    said = capsys.readouterr().out
    assert "Whether that handover finished is not known" in said and "Nora is up." in said
    assert "a new comment is enough" in said  # it goes by the files' letters, not by the people
    assert "People: handed over" not in said
    desk.tools.answer({"handoff.py apply": (3, "unavailable: target-check")})
    with pytest.raises(SystemExit, match="unavailable: target-check"):
        make("up")


@pytest.mark.parametrize(("spoil", "says"), [
    ({"secret.toml": None}, "has no secret.toml"),
    ({"policy.toml": "made-up-token = = 1"}, "policy.toml is not valid TOML"),
    ({"secret.toml": "[credentials]\n"}, "no MEDIA_ENCRYPTION_KEY"),
    ({"config.toml": FILES["config.toml"].replace(REGION, "us-east-1")}, "must be ap-southeast-1"),
    ({"config.toml": "[computer]\nenabled = true\n", "REGION": "ap-east-1"},
     "AWS has none in ap-east-1"),
    ({"policy.toml": f'a = "{"x" * 65_536}"'}, "64 KB"),
    ({"DATABASE_ADDRESS": "postgresql://owner:made-up-password@db.test"}, "a whole address"),
    ({"DATABASE_ADDRESS": ""}, "DATABASE_ADDRESS"),
    ({"FILES": ""}, "FILES="),
    ({"MODE": "dev"}, "live or test"),
    *(({"DOMAIN": wrong}, "DOMAIN must be a whole name") for wrong in (
        "https://nora.example.org", "nora.example.org/", "nora", "*.example.org", "-a.example.org",
        "nora_1.example.org", "192.0.2.1", f"{'a' * 64}.org", f"{'a.' * 127}org")),
    ({"STACK": "Nora/../x"}, "STACK is at most"),
    ({"check_files.py": (1, "Telegram refused the bot token")}, "refused the bot token"),
    ({"handoff.py plan": (2, "refused: invalid-policy-file")}, "invalid-policy-file"),
    ({"docker version": (1, "")}, "docker version"),
    ({"docker image inspect": (0, "sha256:1 amd64"), "NORA_IMAGE": "mine"}, "needs? arm64"),
])
def test_what_is_wrong_is_said_before_anything_is_changed(desk, make, monkeypatch, spoil, says):
    monkeypatch.setattr("sys.stdin", open(os.devnull))
    given = {}
    for name, value in spoil.items():
        if name.endswith(".toml"):
            (desk.folder / name).unlink()
            if value is not None:
                (desk.folder / name).write_text(value)
        elif type(value) is str:
            given[name] = value
    desk.tools.answer({name: value for name, value in spoil.items() if type(value) is tuple})
    with pytest.raises(SystemExit, match=says) as stopped:
        make("up", **given)
    assert "made-up" not in str(stopped.value)
    assert desk.aws.changes == []


def test_the_key_that_opens_her_files_is_never_written_over(desk, make):
    make("up")
    make("down")
    desk.aws.changes.clear()
    (desk.folder / "secret.toml").write_text('[credentials]\nMEDIA_ENCRYPTION_KEY = "another"\n')
    with pytest.raises(SystemExit, match="Put the old one back"):
        make("up", MODE="test")
    assert desk.aws.changes == []


def test_ready_images_are_used_and_only_the_last_one_is_built(desk, make):
    desk.tools.answer({"docker image inspect": (0, "sha256:1 arm64")})
    ready = {"NORA_IMAGE": "ready/nora:1", "PORTAL_IMAGE": "ready/portal:1"}
    make("up", **ready)
    [build] = desk.tools.calls("docker", "build")
    assert {"NORA_IMAGE=ready/nora:1", "PORTAL_IMAGE=ready/portal:1"} < set(build["argv"])
    desk.tools.answer({"docker image inspect": (0, "sha256:2 arm64")})  # the same name anew
    make("up", **ready)
    assert len(set(desk.tools.pushed())) == 2


def test_no_secret_is_printed_or_put_on_a_command_line_and_docker_forgets_its_own(
    desk, make, capsys,
):
    make("up")
    make("status")
    make("down")
    said = capsys.readouterr()
    calls = desk.tools.calls()
    for secret in ("made-up-password", KEY, "made-up-token", PASSWORD):
        assert secret not in said.out + said.err
        assert not [each["argv"] for each in calls if secret in " ".join(each["argv"])]
    # The program itself takes it out of its environment, and only the handover is told.
    told = [each["argv"] for each in calls if "made-up-password" in json.dumps(each["env"])]
    assert len(told) == 1 and "apply" in told[0]
    [login] = desk.tools.calls("docker", "login")
    assert login["typed"] == PASSWORD
    assert desk.tools.calls("docker")[-1]["argv"] == ["docker", "logout", REGISTRY]


def test_down_in_live_keeps_her_data_and_names_it_until_told_by_name(desk, make, capsys):
    make("up")
    make("down")
    kept = [*desk.aws.buckets, *desk.aws.logs, "nora-files", "nora"]
    said = capsys.readouterr().out
    assert len(kept) == 5 and all(f" {name}\n" in said for name in kept)
    assert "PostgreSQL was not touched" in said
    assert [name for name, _ in desk.aws.changes][-1] == "delete_stack"
    with pytest.raises(SystemExit, match="Nothing is deleted"):
        make("down", DELETE_DATA="yes")
    assert desk.aws.buckets and desk.aws.secrets and desk.aws.registries and desk.aws.logs
    make("down", DELETE_DATA="Nora")
    assert not (desk.aws.buckets or desk.aws.secrets or desk.aws.registries or desk.aws.logs)


def test_down_in_test_leaves_nothing(desk, make, capsys):
    desk.aws.fails = [("Schema", "no such database")]  # its log stays, too
    with pytest.raises(SystemExit):
        make("up", MODE="test")
    make("up", MODE="test")
    assert _values(desk)["Mode"] == "test"
    make("down")
    assert not (desk.aws.buckets or desk.aws.secrets or desk.aws.registries or desk.aws.logs)
    capsys.readouterr()
    make("status")
    assert "Nothing of it is there." in capsys.readouterr().out


def test_a_down_that_failed_goes_on_with_the_same_command(desk, make):
    make("up", MODE="test")
    desk.aws.stays = "DELETE_FAILED"
    with pytest.raises(SystemExit, match="GatewayLink: still in use"):
        make("down")
    assert desk.aws.buckets
    desk.aws.stays = "DELETE_FAILED"
    with pytest.raises(SystemExit, match="GatewayLink: still in use"):  # said again
        make("down")
    with pytest.raises(SystemExit, match="make aws-down"):
        make("up")
    desk.aws.stacks[-1]["StackStatus"] = "DELETE_COMPLETE"  # and then somebody stopped the command
    make("down")
    assert not (desk.aws.buckets or desk.aws.secrets or desk.aws.registries or desk.aws.logs)


def test_a_live_stack_is_not_wiped_by_typing_test(desk, make, capsys):
    make("up")
    with pytest.raises(SystemExit, match="made as live and stays so"):
        make("up", MODE="test")
    make("down", MODE="test")
    assert "It was made as live." in capsys.readouterr().out
    assert desk.aws.buckets and desk.aws.secrets and desk.aws.registries and desk.aws.logs


def test_a_test_beside_what_a_live_stack_left_deletes_only_its_own(desk, make):
    make("up")
    make("down")
    [bucket] = desk.aws.buckets
    make("up", MODE="test")
    assert len(desk.aws.buckets) == 2
    make("down")
    assert list(desk.aws.buckets) == [bucket]
    assert set(desk.aws.secrets) == {"nora-files"}
    assert {tags["nora-mode"] for tags in desk.aws.logs.values()} == {"live"}


@pytest.mark.parametrize("before", ["failed", "taken down"])
def test_what_a_test_made_first_is_kept_once_a_live_stack_uses_it(desk, make, before):
    if before == "failed":
        desk.aws.fails = [("Schema", "no such database")]
        with pytest.raises(SystemExit):
            make("up", MODE="test")
    else:
        make("up", MODE="test")
        desk.aws.stacks[-1]["StackStatus"] = "DELETE_COMPLETE"  # and then the command was stopped
    make("up")  # without a word it is live, after a test that failed too
    assert _values(desk)["Mode"] == "live"
    [*_, bucket] = desk.aws.buckets
    desk.aws.stacks[-1]["StackStatus"] = "DELETE_COMPLETE"  # somebody deleted it in the console
    make("down")
    assert set(desk.aws.secrets) == {"nora-files"} and set(desk.aws.registries) == {"nora"}
    assert bucket in desk.aws.buckets
    assert len([name for name in desk.aws.logs if name.endswith("MADEUP2")]) == 2


def test_a_live_stack_whose_secret_still_counts_as_a_tests_takes_it_over_when_it_goes(desk, make):
    make("up")
    for thing in (desk.aws.secrets["nora-files"], desk.aws.registries["nora"]):
        thing["tags"]["nora-mode"] = "test"
    make("down")
    assert desk.aws.secrets and desk.aws.registries


def test_a_name_that_another_stack_has_in_other_letters_is_refused(desk, make):
    make("up")
    desk.aws.changes.clear()
    with pytest.raises(SystemExit, match="taken by another stack, Nora"):
        make("up", STACK="nora")
    assert desk.aws.changes == []


@pytest.mark.parametrize(("status", "commands", "says"), [
    ("CREATE_COMPLETE", ("up", "down"), "not one of Nora's"),
    ("REVIEW_IN_PROGRESS", ("up", "down"), "Delete it in the CloudFormation console"),
    ("UPDATE_ROLLBACK_FAILED", ("up",), "Continue update rollback")])
def test_a_stack_it_can_do_nothing_with_is_left_as_it_is_and_the_way_out_is_said(
    desk, make, status, commands, says,
):
    make("up")
    [stack] = desk.aws.stacks
    stack["StackStatus"] = status
    if status == "CREATE_COMPLETE":  # somebody else's, that happens to have the name
        stack["Parameters"] = [{"ParameterKey": "Size", "ParameterValue": "1"}]
    desk.aws.changes.clear()
    for command in commands:
        with pytest.raises(SystemExit, match=says) as stopped:
            make(command)
        assert str(stopped.value).strip().count("\n") == 0
    assert desk.aws.changes == []


def test_no_name_that_aws_makes_is_too_long_with_the_longest_name_of_a_stack(desk, make):
    longest = max(len(name) for name, made in json.loads(desk.template)["Resources"].items()
                  if made["Type"] in ("AWS::IAM::Role", "AWS::Lambda::Function"))
    make("status", STACK="N" * 18)
    assert 18 + 1 + longest + 1 + 13 <= 64  # AWS ends a name with up to 13 of its own letters
    with pytest.raises(SystemExit, match="at most 18"):
        make("status", STACK="N" * 19)


def test_something_of_another_name_is_left_alone(desk, make):
    make("up", MODE="test")
    other = {"nora-stack": "Other", "nora-mode": "test"}
    role = f"arn:aws:iam::{ACCOUNT}:role/{{}}-SchedulesRole0C1F2B3A-MADEUP"
    ends = f"-{'a' * 32}-20300101T0000"
    desk.aws.buckets |= {
        "nora-files-backup": {"tags": {}, "files": ["a"]},
        # The same in small letters, of a stack whose name is written in another way.
        "nora-files8e6940b8-other": {"tags": {**other, "nora-stack": "NORA"}, "files": ["a"]}}
    desk.aws.logs |= {"Nora-SignInLogF705D151-other": other, "Nora-mine": {}, "NoraTest-x": {}}
    desk.aws.secrets["nora-files-2"] = {"tags": {"nora-mode": "test"}, "versions": ["x"]}
    desk.aws.registries["nora-2"] = {"tags": {"nora-mode": "test"}, "rule": ""}
    desk.aws.schedules = {
        f"reminder{ends}": role.format("Nora"), f"room{ends}": role.format("NoraTest"),
        "backup": role.format("Nora")}
    make("down", DELETE_DATA="Nora")
    assert set(desk.aws.buckets) == {"nora-files-backup", "nora-files8e6940b8-other"}
    assert set(desk.aws.logs) == {"Nora-SignInLogF705D151-other", "Nora-mine", "NoraTest-x"}
    assert set(desk.aws.secrets) == {"nora-files-2"}
    assert set(desk.aws.registries) == {"nora-2"}
    assert set(desk.aws.schedules) == {f"room{ends}", "backup"}


def test_what_somebody_made_by_hand_counts_as_live(desk, make, capsys):
    """The guide had people make the registry and the secret themselves, without a tag."""
    desk.aws.registries["nora"] = {"tags": {}, "rule": ""}
    make("up", MODE="test")
    make("down")
    assert set(desk.aws.registries) == {"nora"}
    assert "in the registry nora\n" in capsys.readouterr().out


def test_the_image_has_a_new_name_only_when_what_goes_into_it_changes(tmp_path):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    (tmp_path / ".gitignore").write_text("*.pyc\n")
    code = tmp_path / "nora"
    code.mkdir()
    (code / "a.py").write_text("1")

    def name() -> str:
        return deploy.fingerprint([code], root=tmp_path)

    first = name()
    (code / "a.pyc").write_text("made by running it")
    (tmp_path / "README.md").write_text("beside it")
    assert name() == first
    (code / "b.py").write_text("new, and not committed")
    second = name()
    (code / "a.py").write_text("2")
    assert len({first, second, name()}) == 3


def test_the_name_of_the_image_covers_all_that_the_three_builds_copy():
    copied = {str(path.relative_to(deploy.ROOT)) for dockerfile, context in (
        (deploy.HERE / "Dockerfile", deploy.HERE), (deploy.ROOT / "Dockerfile", deploy.ROOT),
        (deploy.ROOT / "deploy/portal/Dockerfile", deploy.ROOT))
        for path in deploy.copied(dockerfile, context)}
    assert {"Dockerfile", "deploy/aws/start.py", "nora", "uv.lock", "portal", "app/src",
            "deploy/portal/Dockerfile.dockerignore"} <= copied
    assert all((deploy.ROOT / name).exists() for name in copied)
    # git does not name these, so they must not reach the image either.
    left_out = (deploy.ROOT / "deploy/portal/Dockerfile.dockerignore").read_text().splitlines()
    assert "portal/.env*" in left_out[left_out.index("!portal/"):]
