"""What the written template says, read from the file an installer deploys."""

import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from graphlib import TopologicalSorter
from pathlib import Path

import pytest
import yaml
from aws_cdk import aws_cloudfront as cloudfront

BUCKET = {"Ref": "FILES"}
BUCKET_ARN = {"Fn::GetAtt": ["FILES", "Arn"]}
IN_THE_BUCKET = {"Fn::Join": ["", [BUCKET_ARN, "/*"]]}
#: Not its `Ref`, which AWS documents as this and which is the ID.
COMPUTER_ARN = {"Fn::GetAtt": ["Computer", "CodeInterpreterArn"]}
ORY = Path(__file__).resolve().parents[1] / "ory"
#: The host in the web app's address: the installer's own domain, or else CloudFront's.
HOST = {"Fn::If": ["HasDomain", {"Ref": "Domain"}, {"Fn::GetAtt": ["WebApp", "DomainName"]}]}

#: The one she answers with, and the one she reflects with.
MODELS = ("amazon.nova-2-lite-v1:0", "amazon.ergo-1.0")


def _only(template: dict, kind: str, starts: str = "") -> dict:
    [made] = [made for name, made in _all(template, kind).items() if name.startswith(starts)]
    return made


def _all(template: dict, kind: str) -> dict:
    return {name: made for name, made in template["Resources"].items() if made["Type"] == kind}


def _references(made: object) -> Iterator[str]:
    """What a part of the template names, and so what must be there before it."""
    if isinstance(made, list):
        for each in made:
            yield from _references(each)
    elif isinstance(made, dict):
        for key, value in made.items():
            if key == "Ref":
                yield value
            elif key == "Fn::GetAtt":
                yield value[0]
            elif key == "DependsOn" and "Type" in made:  # a container of the task has one, too
                yield from [value] if isinstance(value, str) else value
            elif key == "Fn::Sub":
                text, names = value if isinstance(value, list) else (value, {})
                yield from set(re.findall(r"\$\{(\w+)", text)) - set(names)
                yield from _references(names)
            else:
                yield from _references(value)


def _named(template: dict, reference: dict) -> str:
    """What a `Ref` or `Fn::GetAtt` names, without the end CDK adds, and on what condition."""
    if "Fn::If" in reference:
        condition, there, otherwise = reference["Fn::If"]
        assert otherwise == {"Ref": "AWS::NoValue"}
        return f"{_named(template, there)} if {condition}"
    [name] = [reference["Ref"]] if "Ref" in reference else reference["Fn::GetAtt"][:1]
    assert name in template["Resources"] or name in template["Parameters"]
    return name if name in template["Parameters"] else name[:-8]


def test_the_template_stands_alone(written, template):
    assert set(template) == {"Parameters", "Conditions", "Resources", "Outputs"}  # no rule
    assert {made["Type"].removeprefix("AWS::") for made in template["Resources"].values()} == {
        "ApiGatewayV2::Api", "ApiGatewayV2::Integration", "ApiGatewayV2::Route",
        "ApiGatewayV2::Stage", "ApiGatewayV2::VpcLink",
        "BedrockAgentCore::CodeInterpreterCustom", "CloudFront::Distribution",
        "CloudWatch::Dashboard", "EC2::InternetGateway", "EC2::Route", "EC2::RouteTable",
        "EC2::SecurityGroup", "EC2::SecurityGroupIngress", "EC2::Subnet",
        "EC2::SubnetRouteTableAssociation", "EC2::VPC", "EC2::VPCGatewayAttachment",
        "ECS::Cluster", "ECS::Service", "ECS::TaskDefinition", "IAM::ManagedPolicy",
        "IAM::Policy", "IAM::Role", "Lambda::Alias", "Lambda::EventSourceMapping", "Lambda::Function",
        "Lambda::Permission", "Lambda::Url", "Lambda::Version", "Scheduler::Schedule", "SQS::Queue",
        "SSM::Parameter", "CloudFormation::CustomResource", "Logs::LogGroup", "S3::Bucket", "S3::BucketPolicy",
        "SecretsManager::Secret", "ServiceDiscovery::PrivateDnsNamespace",
        "ServiceDiscovery::Service"}
    # AWS takes a template of 1 MB from a bucket, which is how deploy.py gives it.
    assert len((written / "Nora.template.json").read_bytes()) <= 1_000_000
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
    assert (made["DeletionPolicy"], made["UpdateReplacePolicy"]) == (
        "RetainExceptOnCreate", "Retain")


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
    assert set(outputs) == {"ConfigToml", "WritePolicy", "DoorPolicy", "SignInToml",
                            "SignInPolicy", "SignInAdminPolicy", "PublicDoorAddress",
                            "WorkQueue", "TelegramAddress", "CloudFrontHost"}
    assert outputs["ConfigToml"] == {"Fn::Join": ["", [
        '[media.rustfs]\nenabled = true\nregion = "', {"Ref": "AWS::Region"},
        '"\nbucket = "', BUCKET, '"\n']]}
    said = "".join(
        part if isinstance(part, str) else "REGION" if part == {"Ref": "AWS::Region"}
        else f"https://{_named(template, part)}" for part in outputs["SignInToml"]["Fn::Join"][1])
    assert tomllib.loads(said) == {"identity": {"managed": {
        "region": "REGION", "kratos_admin_url": "https://SignInApi/kratos-admin",
        "kratos_public_url": "https://SignInApi/kratos-public",
        "keto_read_url": "https://SignInApi/keto-read",
        "keto_write_url": "https://SignInApi/keto-write"}}}
    for output, starts in (("WritePolicy", "FilesWrite"), ("DoorPolicy", "FilesDoor"),
                           ("SignInPolicy", "SignInCall"), ("SignInAdminPolicy", "SignInAdmin")):
        assert outputs[output]["Ref"] in policies and outputs[output]["Ref"].startswith(starts)


def test_the_database_address_is_not_shown(template):
    assert set(template["Parameters"]) == {
        "DatabaseAddress", "ImageUri", "NoraFiles", "FilesVersion", "Mode", "ComputerZone",
        "Domain", "Certificate"}
    address = template["Parameters"]["DatabaseAddress"]
    assert (address["Type"], address["NoEcho"]) == ("String", True)
    assert "Default" not in address and "ROLE:PASSWORD@HOST" in address["ConstraintDescription"]
    # It goes into its secret and nowhere else.
    assert json.dumps(template).count('{"Ref": "DatabaseAddress"}') == 1
    kept = _only(template, "AWS::SecretsManager::Secret", "DatabaseAddressSecret")
    assert kept["Properties"] == {"SecretString": {"Ref": "DatabaseAddress"}}


@pytest.mark.parametrize(("address", "fits"), [
    ("postgresql://me:secret@db.example/nora", True),
    ("postgres://me:secret@db.example/nora", True),
    ("postgresql://me:secret@db.example:5432/nora", True),
    ("postgresql://me:secret@db.example/nora?sslmode=require&channel_binding=require", True),
    ("postgresql://me:secret@db.example:5432/nora?options=endpoint%3Dep-1", True),
    ("postgresql://me:s%2Fe%3Fc%40r%25et@db.example/nora", True),
    ('"postgresql://me:secret@db.example/nora"', False),
    ("'postgresql://me:secret@db.example/nora'", False),
    (" postgresql://me:secret@db.example/nora", False),
    ("postgresql://me:secret@db.example/nora ", False),
    ("postgresql://me:secret@db.example/nora\n", False),
    ("psql postgresql://me:secret@db.example/nora", False),
    ("jdbc:postgresql://me:secret@db.example/nora", False),
    ("host=db.example user=me password=secret sslmode=disable", False),
    ("postgresql://me:sec%ret@db.example/nora", False),
    ("postgresql://me:sec%00ret@db.example/nora", False),
    ("postgresql://me:sec%", False),
    ("postgresql://me:sec/ret@db.example/nora", False),
    ("postgresql://me:sec?ret@db.example/nora", False),
    ("postgresql://me:sec@ret@db.example/nora", False),
    ("postgresql://me:s@e/c?ret@db.example/nora", False),
    ("postgresql://me:sec ret@db.example/nora", False),
    ("postgresql://db.example/nora", False),
    ("postgresql://me@db.example/nora", False),
    ("postgresql://me:secret@db.example", False),
    ("", False),
])
def test_only_a_well_formed_address_is_taken(template, address, fits):
    # CloudFormation matches the whole value, as `fullmatch` does.
    allowed = template["Parameters"]["DatabaseAddress"]["AllowedPattern"]
    assert bool(re.fullmatch(allowed, address)) is fits


def test_aws_makes_every_other_credential(template):
    made = {name[:-8]: secret["Properties"]
            for name, secret in _all(template, "AWS::SecretsManager::Secret").items()}
    del made["DatabaseAddressSecret"]
    assert made == {name: {
        "GenerateSecretString": {"ExcludePunctuation": True, "PasswordLength": 32}}
        for name in ("KratosPassword", "KetoPassword", "KratosSecret")}


def test_a_container_gets_its_own_credentials_and_no_other(template, containers):
    got = {name: {secret["Name"]: _named(template, secret["ValueFrom"])
                  for secret in made.get("Secrets", [])} for name, made in containers.items()}
    assert got == {
        "prepare": {"ADDRESS": "DatabaseAddressSecret", "KRATOS_PASSWORD": "KratosPassword",
                    "KETO_PASSWORD": "KetoPassword"},
        "kratos": {"PASSWORD": "KratosPassword", "SECRETS_DEFAULT": "KratosSecret"},
        "keto": {"PASSWORD": "KetoPassword"}, "router": {}}


def test_no_credential_is_in_the_plain_environment_or_an_output(template, containers):
    secret = set(_all(template, "AWS::SecretsManager::Secret")) | {"DatabaseAddress"}
    plain = [made.get("Environment", []) for made in containers.values()]
    assert [[value["Name"] for value in each] for each in plain] == [
        [], ["SETTINGS", "HELD"], ["SETTINGS", "HELD"], ["SETTINGS"]]
    # They are plain text, and the one reference in them is the web app's address.
    assert set(_references(plain)) == {"WebApp", "Domain"}
    shown = json.dumps([template["Outputs"], plain, [c["Command"] for c in containers.values()]])
    assert not [name for name in secret if name in shown]
    assert "resolve:" not in json.dumps(template)


def test_no_nat_gateway_and_no_way_in_from_the_internet(template):
    assert not _all(template, "AWS::EC2::NatGateway")
    assert len(_all(template, "AWS::EC2::Subnet")) == 3  # two for the task, one for the computer
    groups = _all(template, "AWS::EC2::SecurityGroup").values()
    assert not [group for group in groups if "SecurityGroupIngress" in group["Properties"]]
    way_in = _only(template, "AWS::EC2::SecurityGroupIngress")["Properties"]
    assert "CidrIp" not in way_in and "CidrIpv6" not in way_in
    assert (_named(template, way_in["GroupId"]), way_in["FromPort"], way_in["ToPort"]) == (
        "SignInTaskGroup", 8080, 8080)
    assert _named(template, way_in["SourceSecurityGroupId"]) == "GatewayLinkGroup"
    service = _only(template, "AWS::ECS::Service")["Properties"]
    where = service["NetworkConfiguration"]["AwsvpcConfiguration"]
    assert [_named(template, group) for group in where["SecurityGroups"]] == ["SignInTaskGroup"]
    # Without a NAT gateway its own address is the only way out, to its images and the database.
    assert where["AssignPublicIp"] == "ENABLED"
    link = _only(template, "AWS::ApiGatewayV2::VpcLink")["Properties"]
    assert [_named(template, group) for group in link["SecurityGroupIds"]] == ["GatewayLinkGroup"]


def test_every_route_asks_for_a_signature_and_leads_to_its_own_door(template):
    doors = {}
    for route in _all(template, "AWS::ApiGatewayV2::Route").values():
        assert route["Properties"]["AuthorizationType"] == "AWS_IAM"
        integration = route["Properties"]["Target"]["Fn::Join"][1][1]["Ref"]
        to = template["Resources"][integration]["Properties"]
        assert (to["ConnectionType"], to["IntegrationType"]) == ("VPC_LINK", "HTTP_PROXY")
        doors[route["Properties"]["RouteKey"]] = to["RequestParameters"]
    assert doors == {f"ANY /{door}/{{proxy+}}": {"overwrite:header.x-nora-door": door}
                     for door in ("kratos-public", "kratos-admin", "keto-read", "keto-write")}


METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")


def _allows(template: dict, policy: str, method: str, path: str) -> bool:
    """Whether IAM lets the call through: a `*` matches any text, `/` included."""
    [statement] = _only(template, "AWS::IAM::ManagedPolicy", policy)["Properties"][
        "PolicyDocument"]["Statement"]
    assert (statement["Effect"], statement["Action"]) == ("Allow", "execute-api:Invoke")
    resources = statement["Resource"]
    patterns = []
    for resource in resources if isinstance(resources, list) else [resources]:
        *_, api, call = resource["Fn::Join"][1]
        assert _named(template, api) == "SignInApi" and "?" not in call
        patterns.append(".*".join(map(re.escape, call.split("*"))))
    return any(re.fullmatch(p, f"/$default/{method}{path}", re.S) for p in patterns)


@pytest.mark.parametrize("policy", ["SignInCall", "SignInAdmin"])
@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/kratos-public/sessions/whoami"),
    ("POST", "/kratos-public/self-service/recovery"),
    ("DELETE", "/kratos-public/self-service/logout/api"),
    ("GET", "/keto-read/relation-tuples"),
    ("POST", "/keto-read/relation-tuples/batch/check"),
])
def test_both_policies_allow_the_ordinary_calls_nora_makes(template, policy, method, path):
    assert _allows(template, policy, method, path)


@pytest.mark.parametrize("up", ["..", "%2e%2e", "%2E%2E", ".%2e"])
@pytest.mark.parametrize("path", [
    "/kratos-admin/admin/identities",
    "/kratos-admin/kratos-public/{up}/identities",
    "/kratos-admin/kratos-public/{up}/admin/recovery/code",
    "/kratos-admin/GET/kratos-public/{up}/{up}/identities",
    "/keto-write/admin/relation-tuples",
    "/keto-write/keto-read/{up}/admin/relation-tuples",
    "/keto-write/POST/keto-read/{up}/{up}/admin/relation-tuples",
])
def test_the_ordinary_policy_reaches_no_admin_or_write_route(template, path, up):
    crafted = path.format(up=up)
    assert not [method for method in METHODS if _allows(template, "SignInCall", method, crafted)]
    assert _allows(template, "SignInAdmin", "POST", crafted)


def test_the_services_are_the_ones_deploy_ory_pins_and_sets(containers):
    pinned = yaml.safe_load((ORY / "compose.yaml").read_text())["services"]
    for service in ("kratos", "keto"):
        assert containers[service]["Image"].split("@") == [
            f"oryd/{service}", pinned[service]["image"].split("@")[1]]
        wanted = yaml.safe_load((ORY / service / f"{service}.dev.yaml").read_text())
        settings, held = (each["Value"] for each in containers[service]["Environment"])
        parts = settings["Fn::Join"][1] if service == "kratos" else [settings]
        made = json.loads("".join("HOST" if part == HOST else part for part in parts))
        file = {"kratos": lambda s: s["identity"]["schemas"][0], "keto": lambda s: s["namespaces"]}
        key, name = {"kratos": ("url", "identity.schema.json"),
                     "keto": ("location", "namespaces.ts")}[service]
        assert file[service](made).pop(key) == "file:///tmp/held"
        script, text = containers[service]["Command"][0], held
        assert script.index('printf %s "$HELD" > /tmp/held\n') < script.index(f"{service} migrate")
        whole = (ORY / service / name).read_text()
        if service == "keto":
            assert "//" not in text  # a rule behind it would be off
            whole = re.sub(r"//.*", "", whole)
        if service == "kratos":
            assert json.loads(text) == json.loads(whole)
        for part in (r"\w+|[^\w\s]", r'"[^"]*"'):  # no two words run together, no text changed
            assert service == "kratos" or re.findall(part, text) == re.findall(part, whole)
        del wanted["dsn"], file[service](wanted)[key]
        if service == "kratos":  # a passkey belongs to the one address the web app opens at
            wanted["selfservice"]["methods"]["passkey"]["config"]["rp"] |= {
                "id": "HOST", "origins": ["https://HOST"]}
        assert made == wanted
        assert "--dev" not in containers[service]["Command"][0]
    assert all("@sha256:" in made["Image"] for made in containers.values())


def test_every_database_connection_checks_the_certificate(containers):
    for name in ("prepare", "kratos", "keto"):
        script = containers[name]["Command"][0]
        assert "sslmode=verify-full" in script
        assert script.count("sslmode=") == 1
    assert "sslrootcert=system" in containers["prepare"]["Command"][0]


def test_nothing_serves_before_the_first_step_ended_well(template, containers):
    assert containers["prepare"]["Essential"] is False  # ECS asks this of a step that ends
    for service in ("kratos", "keto"):
        assert containers[service]["Essential"] is True
        assert containers[service]["DependsOn"] == [
            {"ContainerName": "prepare", "Condition": "SUCCESS"}]
        script = containers[service]["Command"][0]
        assert script.startswith("set -eu\n")
        assert script.index(f"{service} migrate ") < script.index(f"exec {service} serve ")
    deployed = _only(template, "AWS::ECS::Service")["Properties"]["DeploymentConfiguration"]
    assert deployed["DeploymentCircuitBreaker"] == {"Enable": True, "Rollback": True}
    assert _only(
        template, "AWS::Logs::LogGroup", "SignInLog")["DeletionPolicy"] == "Retain"  # it says why


def test_the_health_check_asks_alive_and_never_ready(containers):
    asked = {name: made["HealthCheck"]["Command"][-1]
             for name, made in containers.items() if "HealthCheck" in made}
    assert asked == {"kratos": "http://127.0.0.1:4434/health/alive",
                     "keto": "http://127.0.0.1:4466/health/alive"}
    # The first migrations run before a service answers.
    assert {containers[name]["HealthCheck"]["StartPeriod"] for name in asked} == {300}


def test_the_task_is_the_smallest_there_is(template):
    task = _only(template, "AWS::ECS::TaskDefinition")["Properties"]
    assert (task["Cpu"], task["Memory"], task["RuntimePlatform"]["CpuArchitecture"]) == (
        "256", "512", "ARM64")
    assert "DesiredCount" not in _only(template, "AWS::ECS::Service")["Properties"]


def test_only_a_test_runs_the_task_on_spare_capacity(template):
    """In live the service and its cluster say what they said before there was another mode."""
    assert template["Parameters"]["Mode"]["Default"] == "live"
    assert template["Conditions"]["Test"] == {"Fn::Equals": [{"Ref": "Mode"}, "test"]}

    def said(kind: str, test: bool) -> dict:
        chosen = {name: value["Fn::If"][1 if test else 2]
                  if isinstance(value, dict) and "Fn::If" in value else value
                  for name, value in _only(template, kind).get("Properties", {}).items()}
        return {name: value for name, value in chosen.items() if value != {"Ref": "AWS::NoValue"}}

    live, test = (said("AWS::ECS::Service", which) for which in (False, True))
    assert (live.pop("LaunchType"), said("AWS::ECS::Cluster", False)) == ("FARGATE", {})
    assert test.pop("CapacityProviderStrategy") == [
        {"CapacityProvider": "FARGATE_SPOT", "Weight": 1}]
    assert said("AWS::ECS::Cluster", True) == {"CapacityProviders": ["FARGATE_SPOT"]}
    assert live == test
    assert json.dumps(template).count('"Fn::If": ["Test"') == 3  # nothing else differs


def _functions(template: dict) -> dict:
    return {name: made["Properties"]
            for name, made in _all(template, "AWS::Lambda::Function").items()}


def test_each_function_runs_the_image_given_outside_the_network(template):
    made = _functions(template)
    assert {name: each["ImageConfig"]["Command"] for name, each in made.items()} == {
        "Migrate": ["migrate"], "PublicDoor": ["nora.app.public_door_process"],
        "Work": ["nora", "work-door", "--port", "8080"], "Events": ["nora.app.telegram_receiver"]}
    for each in made.values():
        assert (each["PackageType"], each["Architectures"]) == ("Image", ["arm64"])
        assert each["Code"] == {"ImageUri": {"Ref": "ImageUri"}}
        assert "VpcConfig" not in each
        assert "ReservedConcurrentExecutions" not in each  # a new account cannot make the stack
        assert _named(template, each["LoggingConfig"]["LogGroup"]) == "FunctionLog"
        # Names of secrets, never what is in them.
        plain = each["Environment"]["Variables"]
        assert plain["FILES_SECRET"] == {"Ref": "NoraFiles"}
        assert plain["FILES_VERSION"] == {"Ref": "FilesVersion"}  # a snapshot reads it only once
        assert _named(template, plain["DATABASE_SECRET"]) == "DatabaseAddressSecret"
    kept = _only(template, "AWS::Logs::LogGroup", "FunctionLog")
    assert (kept["Properties"], kept["DeletionPolicy"]) == ({"RetentionInDays": 30}, "Retain")


def _statements(template: dict, policy: str) -> list[dict]:
    return _only(template, "AWS::IAM::ManagedPolicy", policy)["Properties"][
        "PolicyDocument"]["Statement"]


@pytest.mark.parametrize(("name", "more"), [
    ("Migrate", []), ("PublicDoor", ["FilesDoor", "SignInAdmin", "StartWork", "ReadAddress"]),
    ("Work", ["FilesWrite", "SignInAdmin", "StartWork", "TakeWork", "Model",
              "UseComputer if HasComputer"]),
    ("Events", ["RecordMessage"])])
def test_a_function_has_the_rights_it_needs_and_no_more(template, name, more):
    role = template["Resources"][_functions(template)[name]["Role"]["Fn::GetAtt"][0]]["Properties"]
    assert set(role) == {"AssumeRolePolicyDocument", "ManagedPolicyArns"}
    assert [_named(template, each) for each in role["ManagedPolicyArns"]] == ["RunNora", *more]


def test_the_computer_has_no_role_and_reaches_no_network(template):
    """What runs there may come from a stranger's text. It has nothing to sign in with, and a
    network that leads nowhere, which is not the one the sign-in task is in."""
    computer = _only(template, "AWS::BedrockAgentCore::CodeInterpreterCustom")["Properties"]
    assert set(computer) == {"Name", "NetworkConfiguration"}  # no ExecutionRoleArn
    # Two installations in one account have two names.
    assert computer["Name"] == {
        "Fn::Join": ["_", {"Fn::Split": ["-", {"Ref": "AWS::StackName"}]}]}
    network = computer["NetworkConfiguration"]
    assert network["NetworkMode"] == "VPC"
    [walls], [room] = network["VpcConfig"]["SecurityGroups"], network["VpcConfig"]["Subnets"]
    made = template["Resources"]
    room, walls = made[room["Ref"]]["Properties"], made[walls["Ref"]]["Properties"]
    assert room["VpcId"] == walls["VpcId"]
    nowhere = room["VpcId"]["Ref"]
    assert made[nowhere]["Properties"]["EnableDnsSupport"] is False
    assert "SecurityGroupIngress" not in walls
    # AWS's way to write that nothing may leave: no address is this one.
    assert [rule["CidrIp"] for rule in walls["SecurityGroupEgress"]] == ["255.255.255.255/32"]
    # Nothing else is in it: no gateway, route, endpoint or task.
    assert {name for name, each in made.items() if nowhere in _references(each)} == {
        "Room", "Walls"}


def test_nothing_of_the_computer_is_made_until_a_zone_is_given_for_it(template):
    """Not every Region has the service, and a stack without a computer must work there too."""
    assert template["Parameters"]["ComputerZone"]["Default"] == ""
    assert template["Conditions"]["HasComputer"] == {
        "Fn::Not": [{"Fn::Equals": [{"Ref": "ComputerZone"}, ""]}]}
    made = {name for name, each in template["Resources"].items() if "Condition" in each}
    assert {re.sub("[0-9A-F]{8}$", "", name) for name in made} == {
        "Nowhere", "Walls", "Room", "Computer", "UseComputer"}
    assert {template["Resources"][name]["Condition"] for name in made} == {"HasComputer"}
    # AWS holds an address in the network for hours, and a stack that had to delete it would fail.
    assert {name for name in made if template["Resources"][name].get("DeletionPolicy") == "Retain"
            } == {"Nowhere", "Walls", "Room"}
    room = template["Resources"]["Room"]["Properties"]
    assert room["AvailabilityZoneId"] == {"Ref": "ComputerZone"} and "AvailabilityZone" not in room
    # What is always there names them only where they are there.
    for name in set(template["Resources"]) - made:
        always = json.loads(json.dumps(template["Resources"][name]), object_hook=lambda part: (
            {} if part.get("Fn::If", [""])[0] == "HasComputer" else part))
        assert not made & set(_references(always))


def test_her_work_alone_may_use_the_computer_and_only_this_one(template):
    told = {name: each["Environment"]["Variables"].get("COMPUTER")
            for name, each in _functions(template).items()}
    there = {"Fn::If": ["HasComputer", COMPUTER_ARN, {"Ref": "AWS::NoValue"}]}
    assert told == {"Work": there, "PublicDoor": None, "Events": None, "Migrate": None}
    assert _statements(template, "UseComputer") == [{
        "Effect": "Allow", "Resource": COMPUTER_ARN, "Action": [
            "bedrock-agentcore:StartCodeInterpreterSession",
            "bedrock-agentcore:InvokeCodeInterpreter",
            "bedrock-agentcore:StopCodeInterpreterSession"]}]


def test_the_web_apps_address_is_told_or_read_and_makes_no_circle(template):
    """The sign-in service and the functions after it are told. The one that the address leads to
    is told a domain only: CloudFront's address it reads by a name that is another for each stack."""
    told = {name: each["Environment"]["Variables"].get("PORTAL")
            for name, each in _functions(template).items()}
    address = {"Fn::Join": ["", ["https://", HOST]]}
    own = {"Fn::Join": ["", ["https://", {"Ref": "Domain"}]]}
    assert told == {"PublicDoor": {"Fn::If": ["HasDomain", own, {"Ref": "AWS::NoValue"}]}, "Work": address, "Events": address,
                    "Migrate": "https://localhost"}  # it runs before there is one
    assert template["Outputs"]["PublicDoorAddress"]["Value"] == address
    name = "web-app-${AWS::StackName}"
    assert _functions(template)["PublicDoor"]["Environment"]["Variables"][
        "PORTAL_NAME"] == {"Fn::Sub": name}
    assert _only(template, "AWS::SSM::Parameter")["Properties"] == {
        "Name": {"Fn::Sub": name}, "Type": "String", "Value": address}
    assert _statements(template, "ReadAddress") == [{
        "Effect": "Allow", "Action": "ssm:GetParameter", "Resource": {"Fn::Sub": (
            "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/" + name)}}]
    made = template["Resources"]
    order = [*TopologicalSorter({  # it raises on a circle
        name: set(_references(each)) & set(made) for name, each in made.items()}).static_order()]
    [task] = _all(template, "AWS::ECS::TaskDefinition")
    assert order.index("PublicDoorUrl") < order.index("WebApp") < order.index(task)


#: AWS's own policies: https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/,
#: using-managed-cache-policies.html and using-managed-origin-request-policies.html.
KEEPS = cloudfront.CachePolicy.CACHING_OPTIMIZED.cache_policy_id  # by no cookie, query or sign-in
KEEPS_NOTHING = cloudfront.CachePolicy.CACHING_DISABLED.cache_policy_id
ALL_BUT_THE_HOST = (
    cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER.origin_request_policy_id)


def test_cloudfront_keeps_the_web_apps_files_and_nothing_that_is_somebodys(template):
    """What may be kept is a list of two folders, whose files are the same for everybody, and is asked
    for without anything of who asks. All else is passed on whole and never kept."""
    settings = _only(template, "AWS::CloudFront::Distribution")["Properties"]["DistributionConfig"]
    assert not {"CustomErrorResponses", "Logging", "WebACLId"} & set(settings)
    secure = {"TargetOriginId": "door", "ViewerProtocolPolicy": "redirect-to-https"}
    assert settings["CacheBehaviors"] == [
        {"PathPattern": path, "CachePolicyId": KEEPS, **secure}
        for path in ("/assets/*", "/basemap/*")]
    rest = dict(settings["DefaultCacheBehavior"])
    assert set(rest.pop("AllowedMethods")) == {*METHODS, "OPTIONS"}
    assert rest == {"CachePolicyId": KEEPS_NOTHING, "OriginRequestPolicyId": ALL_BUT_THE_HOST,
                    **secure}
    # They are the folders whose files Caddy lets a browser keep, and none leads to Nora's door.
    home = (ORY.parent / "portal/Caddyfile").read_text()
    [kept] = re.findall(r"@hashed \{\s+path (.+)", home)
    assert [each["PathPattern"] for each in settings["CacheBehaviors"]] == kept.split()
    assert re.search(
        r'header @hashed \{\s+match status 2xx 304\s+Cache-Control "public, [^}]+\}\s+'
        r"header @hashed >Cache-Control no-store", home)  # or one refusal would be everybody's


def test_cloudfront_waits_as_long_as_the_function_may_take(template):
    settings = _only(template, "AWS::CloudFront::Distribution")["Properties"]["DistributionConfig"]
    [origin] = settings["Origins"]
    assert origin == {
        "Id": "door", "ConnectionAttempts": 1, "DomainName": {"Fn::Select": [2, {"Fn::Split": [
            "/", {"Fn::GetAtt": ["PublicDoorUrl", "FunctionUrl"]}]}]},
        "CustomOriginConfig": {
            "OriginProtocolPolicy": "https-only", "OriginSSLProtocols": ["TLSv1.2"],
            "OriginReadTimeout": _functions(template)["PublicDoor"]["Timeout"]}}


def test_the_pages_their_server_and_its_settings_are_those_of_home():
    """Not a copy of them: `deploy/portal`'s own image is what the function's is made with."""
    recipe = Path(__file__).with_name("Dockerfile").read_text()
    assert re.findall(r"^COPY --from=portal (.+)$", recipe, re.M) == [
        "/srv /srv", "/etc/caddy/Caddyfile /etc/caddy/", "/usr/bin/caddy /opt/nora/caddy"]
    home = (ORY.parent / "portal/Dockerfile").read_text()
    assert re.search(r"^COPY --chmod=644 deploy/portal/Caddyfile .*/etc/caddy/$", home, re.M)
    assert re.search(r"^COPY --from=app /nora/portal/dist /srv$", home, re.M)
    # What the function adds to those settings: she is asked for before a call goes to her door. The
    # paths are home's, and two that the door answers there on a port of its own. No header is added.
    added = Path(__file__).with_name("door.caddy").read_text()
    [at_home] = re.findall(r"@door path (.+)", (ORY.parent / "portal/Caddyfile").read_text())
    assert re.findall(r"@nora path (.+)", added) == [f"{at_home} /live /ready"]
    assert added.index("import afresh") < added.index("forward_auth {$NORA_WAKE}") < added.index(
        "reverse_proxy {$NORA_PUBLIC_DOOR}")
    assert not re.search(r"^\s*header", added, re.M)


@pytest.mark.parametrize("folder", ["aws", "portal"])
def test_an_image_can_be_read_whatever_the_umask_of_the_checkout_was(folder):
    """What runs there is not the user who owns the files, and Docker keeps their modes."""
    recipe = (ORY.parent / folder / "Dockerfile").read_text()
    copied = re.findall("^COPY (?!--from=).+", recipe.rpartition("\nFROM ")[2], re.M)
    assert copied and all(line.startswith("COPY --chmod=644 ") for line in copied)
    if folder == "portal":
        assert "RUN npm run build && chmod -R a+rX dist\n" in recipe


def test_what_takes_telegrams_messages_reads_and_nudges_and_changes_nothing(template):
    calls, send = _statements(template, "RecordMessage")
    assert (send["Action"], _named(template, send["Resource"])) == ("sqs:SendMessage", "Queue")
    assert [_text(each).partition("$default/")[2] for each in calls["Resource"]] == [
        "GET/keto-read/*", "POST/keto-read/*"]


def test_every_function_reads_her_files_and_writes_its_log(template):
    secret, send_spans, log = _statements(template, "RunNora")
    assert secret["Action"] == "secretsmanager:GetSecretValue"
    assert [_named(template, each) for each in secret["Resource"]] == [
        "NoraFiles", "DatabaseAddressSecret"]
    assert log["Action"] == ["logs:CreateLogStream", "logs:PutLogEvents"]
    # The group of her spans as X-Ray's page asks for it: by its own name, and with `:*` after it.
    assert [_named(template, each) for each in log["Resource"][:2]] == ["FunctionLog", "Spans"]
    *before, name = log["Resource"][2]["Fn::Join"][1]
    assert (before[-1], _named(template, name)) == (":log-group:", "Spans")
    assert (send_spans["Action"], send_spans["Resource"]) == ("xray:PutTraceSegments", "*")


def test_her_spans_have_a_log_group_of_their_own_and_nothing_else_traces(template):
    kept = _only(template, "AWS::Logs::LogGroup", "Spans")
    assert (kept["Properties"], kept["DeletionPolicy"]) == ({"RetentionInDays": 30}, "Delete")
    for each in _functions(template).values():
        assert _named(template, each["Environment"]["Variables"]["SPANS"]) == "Spans"
        assert "TracingConfig" not in each  # or AWS keeps its part of a trace somewhere else


def test_one_page_shows_her_functions_her_queue_and_her_models(template):
    body, names = _only(template, "AWS::CloudWatch::Dashboard")["Properties"][
        "DashboardBody"]["Fn::Sub"]
    assert _named(template, names["Name"]) == "Queue"
    shown = set()
    for each in json.loads(body)["widgets"]:
        line: tuple = ()
        for metric in each["properties"]["metrics"]:  # a dot is what the line before says there
            line = tuple(line[at] if part == "." else part for at, part in enumerate(metric))
            shown.add(line)
    assert shown == {
        *(("AWS/Lambda", metric, "FunctionName", f"${{{name}}}")
          for name in ("PublicDoor", "Events", "Work")
          for metric in ("Invocations", "Errors", "Duration")),
        ("AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", "${Name}"),
        *(("AWS/Bedrock", metric, "ModelId", f"global.{model}") for model in MODELS
          for metric in ("InputTokenCount", "CacheReadInputTokenCount",
                         "CacheWriteInputTokenCount", "OutputTokenCount"))}
    assert {"PublicDoor", "Events", "Work"} <= set(template["Resources"])  # what `${…}` names


def test_the_schema_is_brought_up_to_date_before_the_door_changes(template):
    step = _only(template, "AWS::CloudFormation::CustomResource")["Properties"]
    assert step["ServiceToken"] == {"Fn::GetAtt": ["Migrate", "Arn"]}
    # So that a new image runs it again, and new files, which another database comes with.
    assert (step["Image"], step["Files"]) == ({"Ref": "ImageUri"}, {"Ref": "FilesVersion"})
    # The stack hears of a function that was cut off, and does not wait the usual hour for it.
    assert _functions(template)["Migrate"]["Timeout"] < step["ServiceTimeout"] <= 900
    for name in ("PublicDoor", "Work", "Events"):
        assert template["Resources"][name]["DependsOn"] == ["Schema"]


def test_her_work_is_started_once_her_sign_in_service_can_answer(template):
    """To publish it is to start her, which fails without that service, and with it the first
    deploy: the task, the way to it through the gateway, and the port that lets the gateway in."""
    waits = set(template["Resources"]["WorkVersion"]["DependsOn"])
    needed = {name for kind in ("ECS::Service", "ApiGatewayV2::Route", "ApiGatewayV2::Stage",
                                "ApiGatewayV2::Integration", "EC2::SecurityGroupIngress")
              for name in _all(template, f"AWS::{kind}")}
    assert len(needed) == 11 and needed <= waits


def test_a_version_is_made_again_when_the_template_changes_what_it_is_made_of(tmp_path, template):
    """CloudFormation makes one only for another description."""
    app = Path(__file__).with_name("app.py")

    def described(old: str, new: str) -> list[dict]:
        text = app.read_text()
        assert text.count(old) == 1, old
        (tmp_path / "app.py").write_text(
            f"__file__ = {str(app)!r}\n" + text.replace(old, new))
        subprocess.run([sys.executable, "app.py"], cwd=tmp_path, check=True)
        made = json.loads((tmp_path / "cdk.out/Nora.template.json").read_text())["Resources"]
        return [made[f"{name}Version"]["Properties"]["Description"] for name in ("Work", "Events")]

    work, events = described("import hashlib", "import hashlib  # nothing else")
    assert [work, events] == [template["Resources"][f"{name}Version"]["Properties"]["Description"]
                              for name in ("Work", "Events")]
    for old, new, of_both in (
            ("memory=512", "memory=1024", False), ("seconds=60, memory", "seconds=59, memory", False),
            ('"AWS_LWA_PORT": "9113"', '"OTHER": "9113"', False),
            ('stack, f"{name}Role"', 'stack, f"{name}Self"', True),
            ("log_group=function_log.", "log_group=spans.", True)):
        now = described(old, new)
        assert now[1] != events and (now[0] != work) == of_both, old


def test_whoever_waits_for_her_is_answered_from_a_snapshot_that_a_change_replaces(template):
    """AWS keeps a snapshot of a published version alone, and one is never changed: CloudFormation
    makes another when its description does."""
    made = _functions(template)
    assert {name for name, each in made.items() if "SnapStart" in each} == {
        "Work", "Events", "PublicDoor"}
    said = []
    for name in ("Work", "Events", "PublicDoor"):
        assert made[name]["SnapStart"] == {"ApplyOn": "PublishedVersions"}
        version = template["Resources"][f"{name}Version"]["Properties"]
        assert version["FunctionName"] == {"Ref": name}
        (itself, *rest) = version["Description"]["Fn::Join"][1]
        assert rest == [{"Ref": "FilesVersion"}, " ", {"Ref": "ImageUri"}]
        said.append(itself)
    assert re.fullmatch(r"[0-9a-f]{8} ", said[0]) and len(set(said)) == 3
    for name in ("Events", "PublicDoor"):  # the calls go to the version that has it
        assert _only(template, "AWS::Lambda::Alias", f"{name}Now")["Properties"] == {
            "Name": "now", "FunctionName": {"Ref": name},
            "FunctionVersion": {"Fn::GetAtt": [f"{name}Version", "Version"]}}


def test_only_the_web_api_and_telegram_have_an_address_and_it_is_open_to_all(template):
    """Each decides by itself whom it answers. Her work and the migration have none."""
    made = _functions(template)
    assert made["PublicDoor"]["Environment"]["Variables"][
        "AWS_LWA_INVOKE_MODE"] == "response_stream"
    # It is ready with the pages, and AWS takes its snapshot then: the door needs the address of a
    # function that no installation has before its first snapshot.
    assert made["PublicDoor"]["Environment"]["Variables"]["AWS_LWA_READINESS_CHECK_PATH"] == "/"
    # The port that asks for Telegram's secret, and not the bridge's own actions.
    assert made["Events"]["Environment"]["Variables"]["AWS_LWA_PORT"] == "9113"
    addresses = [each["Properties"] for each in _all(template, "AWS::Lambda::Url").values()]
    allowed = [each["Properties"] for each in _all(template, "AWS::Lambda::Permission").values()]
    assert addresses == [
        {"AuthType": "NONE", "InvokeMode": "RESPONSE_STREAM", "Qualifier": "now",
         "TargetFunctionArn": {"Ref": "PublicDoor"}},
        {"AuthType": "NONE", "Qualifier": "now", "TargetFunctionArn": {"Ref": "Events"}}]
    assert template["Resources"]["EventsUrl"]["DependsOn"] == ["EventsNow"]
    assert "PublicDoorNow" in template["Resources"]["PublicDoorUrl"]["DependsOn"]
    assert allowed == [each for function in ({"Ref": "PublicDoorNow"}, {"Ref": "EventsNow"}) for each in (
        {"Action": "lambda:InvokeFunctionUrl", "FunctionName": function,
         "FunctionUrlAuthType": "NONE", "Principal": "*"},
        {"Action": "lambda:InvokeFunction", "FunctionName": function,
         "InvokedViaFunctionUrl": True, "Principal": "*"})]
    assert template["Outputs"]["TelegramAddress"]["Value"] == {
        "Fn::Join": ["", [{"Fn::GetAtt": ["EventsUrl", "FunctionUrl"]}, "telegram"]]}


def _text(joined: dict) -> str:
    """The text of a `Fn::Join`, with the name of what each reference stands for."""
    return "".join(part if isinstance(part, str) else next(iter(part.values()))
                   for part in joined["Fn::Join"][1])


def test_the_queue_starts_her_work_one_message_at_a_time_and_seldom_twice(template):
    queue, work = _only(template, "AWS::SQS::Queue")["Properties"], _functions(template)["Work"]
    assert work["Timeout"] == 1800
    # Without `ContentBasedDeduplication`, which takes two equal messages for one.
    assert queue == {"FifoQueue": True, "MessageRetentionPeriod": 3600, "VisibilityTimeout": 1800}
    started = dict(_only(template, "AWS::Lambda::EventSourceMapping")["Properties"])
    assert _named(template, started.pop("EventSourceArn")) == "Queue"
    assert started == {"FunctionName": {"Ref": "WorkVersion"}, "BatchSize": 1,
                       "ScalingConfig": {"MaximumConcurrency": 20}}
    told = work["Environment"]["Variables"]
    assert told["AWS_LWA_PASS_THROUGH_PATH"] == "/work"
    # With it a failure would hide the message, and hold back its room, for half an hour.
    assert "AWS_LWA_ERROR_STATUS_CODES" not in told
    [take] = _statements(template, "TakeWork")
    assert take["Action"] == ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    assert _named(template, take["Resource"]) == "Queue"


def test_recorded_work_and_the_sweep_reach_the_queue(template):
    for name in ("PublicDoor", "Work", "Events"):
        told = _functions(template)[name]["Environment"]["Variables"]
        assert (_named(template, told["QUEUE"]), _named(template, told["SCHEDULE_ROLE"])) == (
            "Queue", "SchedulesRole")
    send, later, hand = _statements(template, "StartWork")
    assert (send["Action"], _named(template, send["Resource"])) == ("sqs:SendMessage", "Queue")
    assert later["Action"] == "scheduler:CreateSchedule"
    assert _text(later["Resource"]).endswith("AWS::AccountId:schedule/default/*")
    assert (hand["Action"], _named(template, hand["Resource"]), hand["Condition"]) == (
        "iam:PassRole", "SchedulesRole",
        {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}})
    role = _only(template, "AWS::IAM::Role", "SchedulesRole")["Properties"]
    [trust] = role["AssumeRolePolicyDocument"]["Statement"]
    assert (trust["Principal"], trust["Condition"]) == (
        {"Service": "scheduler.amazonaws.com"},
        {"StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}})
    assert [policy["PolicyDocument"]["Statement"] for policy in role["Policies"]] == [[send]]

    sweep = _only(template, "AWS::Scheduler::Schedule")["Properties"]
    assert sweep["ScheduleExpression"] == "rate(1 hour)"
    assert _named(template, sweep["Target"]["RoleArn"]) == "SchedulesRole"
    assert _text(sweep["Target"]["Arn"]).endswith(":scheduler:::aws-sdk:sqs:sendMessage")
    message = json.loads(_text(sweep["Target"]["Input"]))
    assert message.pop("QueueUrl").startswith("Queue")
    assert json.loads(message.pop("MessageBody")) == {"kind": "sweep"}
    assert message == {"MessageGroupId": "sweep",
                       "MessageDeduplicationId": "<aws.scheduler.execution-id>"}


def test_her_work_may_ask_two_models_through_their_global_profiles(template):
    profile, models = _statements(template, "Model")
    ask = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    assert profile["Action"] == models["Action"] == ask
    here = "arn:AWS::Partition:bedrock:AWS::Region:"
    assert [_text(each) for each in profile["Resource"]] == [
        f"{here}AWS::AccountId:inference-profile/global.{model}" for model in MODELS]
    assert [_text(each) for each in models["Resource"]] == [
        f"{where}foundation-model/{model}" for model in MODELS
        for where in (f"{here}:", "arn:AWS::Partition:bedrock:::")]
    assert models["Condition"] == {
        "StringEquals": {"bedrock:InferenceProfileArn": profile["Resource"]}}
