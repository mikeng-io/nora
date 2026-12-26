"""An AWS account in memory, below the library's last step: its clients, checks, waiters and pages
are real, and what is answered must have the shape AWS documents. No network."""

import base64
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import boto3
import botocore.session
from botocore.validate import validate_parameters

ACCOUNT, REGION = "123456789012", "ap-southeast-1"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
API = f"https://made-up.execute-api.{REGION}.amazonaws.com"
PASSWORD = "made-up-registry-password"  # noqa: S105 -- generated, never a real one
NOW = datetime(2030, 1, 1, tzinfo=UTC)
#: What the template makes and the deletion of its stack leaves.
KEPT = {"SignInLogF705D151": "AWS::Logs::LogGroup", "FunctionLog8BFF2AE2": "AWS::Logs::LogGroup",
        "Files8E6940B8": "AWS::S3::Bucket"}


class Refused(Exception):
    def __init__(self, code: str, says: str = "made up") -> None:
        super().__init__(code)
        self.code, self.says = code, says


def _pages(all_: list, token: str | None, says: str, name: str) -> dict:
    """What AWS answers of a long list: a part, and a token for the next."""
    start = int(token or 0)
    more = {says: str(start + 2)} if start + 2 < len(all_) else {}
    return {name: all_[start:start + 2], **more}


def _computer(given: list[dict]) -> bool:
    """Whether the values given to a stack ask for a computer."""
    return any(each["ParameterKey"] == "ComputerZone" and each["ParameterValue"] for each in given)


def _tags(given: list[dict]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in given}


def _listed(tags: dict[str, str]) -> list[dict]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


class Account:
    """`changes` names every call that changes something, in order, with what it was given; `passing`
    those on the bucket that the template passes through, which each `up` makes and deletes."""

    def __init__(self, pushed: Callable[[], list[str]]) -> None:
        self.pushed = pushed  # the images that the made-up docker has sent
        self.changes: list[tuple[str, dict]] = []
        self.passing: list[tuple[str, dict]] = []
        self.stacks: list[dict] = []
        self.secrets: dict[str, dict] = {}
        self.registries: dict[str, dict] = {}
        self.buckets: dict[str, dict] = {}
        self.logs: dict[str, dict] = {}
        #: The computers' networks: tags, subnets and groups, and whether AWS has an address there,
        #: which it holds for hours after the computer is gone.
        self.networks: dict[str, dict] = {}
        self.made_networks = 0
        self.schedules: dict[str, str] = {}  # with the role of each
        self.hours = 0  # that have gone by: every change takes one
        self.tasks: list[datetime] = []  # when each running task of the sign-in service was made
        self.falls_back = False  # the next new task does not start, and AWS keeps the old one
        self.fails: list[tuple[str, str]] = []  # what goes wrong in the next stack, and why
        self.lines: list[str] = []  # what the functions wrote into their log
        self.region = ""  # that the call went to
        #: By their Region and ARN: the names on each, its state, and the kind of its key.
        self.certificates: dict[tuple[str, str], tuple[list[str], str, str]] = {}
        self.stays = ""  # the state the next deletion of a stack ends in, when it fails

    def session(self, region_name: str | None = None) -> boto3.Session:
        core = botocore.session.get_session()
        core.set_credentials("made-up", "made-up")
        given: dict[str, dict] = {}

        def remember(params, model, **_):
            given[model.name] = dict(params)

        def answer(model, request_signer, **_):
            self.region = request_signer.region_name
            ask = given.pop(model.name)
            name = re.sub(r"(?<!^)(?=[A-Z])", "_", model.name).lower()
            if "-template-" in ask.get("Bucket", ""):
                self.passing.append((name, ask))
            elif not re.match("get|list|describe", name):
                self.hours += 1
                self.changes.append((name, ask))
            try:
                said = getattr(self, name)(**ask) or {}
            except Refused as exc:
                return SimpleNamespace(status_code=400), {
                    "Error": {"Code": exc.code, "Message": exc.says}, "ResponseMetadata": {}}
            if model.output_shape:
                validate_parameters(said, model.output_shape)
            return SimpleNamespace(status_code=200), {**said, "ResponseMetadata": {}}

        core.register("before-parameter-build", remember)
        core.register("before-call", answer)
        return boto3.Session(botocore_session=core, region_name=region_name)

    def changed(self, name: str) -> list[dict]:
        return [ask for each, ask in self.changes if each == name]

    def now(self) -> datetime:
        return NOW + timedelta(hours=self.hours)

    # --- Who, and the stack.

    def get_caller_identity(self):
        return {"Account": ACCOUNT}

    def _stack(self, wanted: str) -> dict:
        for stack in reversed(self.stacks):
            if wanted == stack["StackId"] or (
                    wanted == stack["StackName"] and stack["StackStatus"] != "DELETE_COMPLETE"):
                return stack
        raise Refused("ValidationError", f"Stack with id {wanted} does not exist")

    def describe_stacks(self, StackName):
        stack = self._stack(StackName)
        hidden = [{**each, "ParameterValue": "****"} if each["ParameterKey"] == "DatabaseAddress"
                  else each for each in stack["Parameters"]]
        return {"Stacks": [{key: value for key, value in stack.items() if key[0] != "_"}
                           | {"Parameters": hidden}]}

    def _read(self, address: str, given: list[dict]) -> str:
        """The template, read from its bucket within the call, and whether it fits what is given."""
        assert address.startswith(f"https://s3.{REGION}.amazonaws.com/")
        name, key = address.split("/")[3:]
        template = self.buckets[name]["held"][key].decode()
        if len(template.encode()) > 1_000_000:
            raise Refused("ValidationError", "Template may not exceed 1000000 bytes in size.")
        asked = json.loads(template)["Parameters"]
        values = {each["ParameterKey"]: each["ParameterValue"] for each in given}
        assert set(values) <= set(asked)
        assert {name for name, each in asked.items() if "Default" not in each} <= set(values)
        assert values.get("Mode", "live") in asked["Mode"]["AllowedValues"]
        return template

    def create_stack(self, StackName, TemplateURL, Parameters, Tags,
                     Capabilities):
        template = self._read(TemplateURL, Parameters)
        try:
            self._stack(StackName)
        except Refused:
            pass
        else:
            raise Refused("AlreadyExistsException")
        number = len(self.stacks) + 1
        stack = {"StackName": StackName, "CreationTime": NOW, "Tags": Tags,
                 "StackId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{StackName}/{number}",
                 "Parameters": Parameters, "_template": template, "_events": []}
        self.stacks.append(stack)
        stack["_written"], self.tasks = self.now(), [self.now() + timedelta(minutes=1)]
        ends = f"MADEUP{number}"
        stack["_parts"] = {logical: (
            f"{StackName}-{logical}-{ends}" if kind != "AWS::S3::Bucket"
            else f"{StackName}-{logical}-{ends}".lower(), kind) for logical, kind in {
                **KEPT, "DatabaseAddressSecretFE9D867B": "AWS::SecretsManager::Secret",
                "ClusterEB0386A7": "AWS::ECS::Cluster",
                "SignInService4756C22B": "AWS::ECS::Service"}.items()}
        tags = _tags(Tags) | {"aws:cloudformation:stack-name": StackName}
        self._network(stack)
        self._event(stack, StackName, "CREATE_IN_PROGRESS")
        for logical, (name, kind) in stack["_parts"].items():
            if kind == "AWS::Logs::LogGroup":
                self.logs[name] = {**tags}
            elif kind == "AWS::S3::Bucket" and not self.fails:
                self.buckets[name] = {"tags": {**tags}, "files": ["a", "b"]}
            self._event(stack, logical, "CREATE_COMPLETE")
        return self._end(stack, "CREATE", "ROLLBACK_COMPLETE")

    def update_stack(self, StackName, TemplateURL, Parameters, Tags,
                     Capabilities):
        template = self._read(TemplateURL, Parameters)
        stack = self._stack(StackName)
        if stack["StackStatus"] == "ROLLBACK_COMPLETE":
            raise Refused("ValidationError", "in ROLLBACK_COMPLETE it can not be updated.")
        if (template, Parameters, Tags) == (
                stack["_template"], stack["Parameters"], stack["Tags"]):
            self.changes.pop()
            raise Refused("ValidationError", "No updates are to be performed.")
        self._event(stack, StackName, "UPDATE_IN_PROGRESS")
        if not self.fails:
            if Parameters[0] != stack["Parameters"][0]:  # the address: its secret changes, no task
                stack["_written"] = self.now()
            had = stack["Parameters"]
            stack |= {"_template": template, "Parameters": Parameters, "Tags": Tags}
            if _computer(had) != _computer(Parameters):
                self._network(stack)
        elif _computer(Parameters) and not _computer(stack["Parameters"]):
            self._network({**stack, "Parameters": Parameters, "_parts": {}})  # AWS undid the rest
        return self._end(stack, "UPDATE", "UPDATE_ROLLBACK_COMPLETE")

    def _network(self, stack: dict) -> None:
        kind, made = "AWS::EC2::VPC", stack["_parts"]
        if not _computer(stack["Parameters"]):
            if "Nowhere" in made:
                made["Nowhere"] = (made["Nowhere"][0], f"{kind} DELETE_SKIPPED")
            return
        self.made_networks += 1
        number = f"{self.made_networks:017x}"
        made["Nowhere"] = (f"vpc-{number}", kind)
        self.networks[f"vpc-{number}"] = {
            "tags": _tags(stack["Tags"]) | {
                "Name": f"{stack['StackName']} computer",
                "aws:cloudformation:stack-name": stack["StackName"]},
            "subnets": [f"subnet-{number}"], "groups": [f"sg-{number}", f"sg-{number[::-1]}"],
            "held": True}

    def _event(self, stack: dict, logical: str, status: str, reason: str = "") -> None:
        physical, kind = stack.get("_parts", {}).get(logical, ("", "AWS::Lambda::Function"))
        if logical == stack["StackName"]:
            physical, kind = stack["StackId"], "AWS::CloudFormation::Stack"
        stack["_events"].insert(0, {
            "StackId": stack["StackId"], "EventId": str(len(stack["_events"])),
            "Timestamp": self.now(),
            "StackName": stack["StackName"], "LogicalResourceId": logical, "ResourceType": kind,
            "PhysicalResourceId": physical, "ResourceStatus": status,
            **({"ResourceStatusReason": reason} if reason else {})})

    def _end(self, stack: dict, did: str, undone: str) -> dict:
        for logical, reason in self.fails:
            self._event(stack, logical, f"{did}_FAILED", reason)
        stack["StackStatus"] = undone if self.fails else f"{did}_COMPLETE"
        self.fails = []
        host = "made-up.cloudfront.net"
        given = {each["ParameterKey"]: each["ParameterValue"] for each in stack["Parameters"]}
        sign_in = "[identity.managed]\n" + "".join(
            f'{name}_url = "{API}/{name.replace("_", "-")}"\n'
            for name in ("kratos_admin", "kratos_public", "keto_read", "keto_write"))
        stack["Outputs"] = [{"OutputKey": key, "OutputValue": value} for key, value in {
            "PublicDoorAddress": f"https://{given.get('Domain') or host}", "CloudFrontHost": host,
            "SignInToml": sign_in,
            "TelegramAddress": "https://events.lambda-url.on.aws/telegram"}.items()]
        return {"StackId": stack["StackId"]}

    def list_stack_resources(self, StackName, NextToken=None):
        return _pages([
            {"LogicalResourceId": logical, "PhysicalResourceId": name, "ResourceType": kind,
             "LastUpdatedTimestamp": NOW, "ResourceStatus": status or "CREATE_COMPLETE"}
            for logical, (name, whole) in self._stack(StackName)["_parts"].items()
            for kind, _, status in [whole.partition(" ")]],
            NextToken, "NextToken", "StackResourceSummaries")

    def describe_stack_events(self, StackName, NextToken=None):
        return _pages(self._stack(StackName)["_events"], NextToken, "NextToken", "StackEvents")

    def delete_stack(self, StackName):
        stack = self._stack(StackName)
        self._event(stack, stack["StackName"], "DELETE_IN_PROGRESS")
        parts = json.loads(stack["_template"])["Resources"]
        if any(each["held"] and each["tags"]["nora-stack"] == stack["StackName"]
               for each in self.networks.values()) and not all(
                   parts[part].get("DeletionPolicy") == "Retain"
                   for part in ("Nowhere", "Walls", "Room")):
            self.stays = "DELETE_FAILED"
        stack["StackStatus"], self.stays = self.stays or "DELETE_COMPLETE", ""
        if stack["StackStatus"] == "DELETE_FAILED":
            self._event(stack, "GatewayLink", "DELETE_FAILED", "still in use")

    # --- Its secrets: the stack's own holds the database's address, `up`'s the four files.

    def _secret(self, name: str) -> dict:
        if name not in self.secrets:
            raise Refused("ResourceNotFoundException")
        return self.secrets[name]

    def create_secret(self, Name, SecretString, Tags, ClientRequestToken):
        self.secrets[Name] = {"tags": _tags(Tags), "versions": [SecretString]}
        return self._told(Name)

    def put_secret_value(self, SecretId, SecretString, ClientRequestToken):
        self._secret(SecretId)["versions"].append(SecretString)
        return self._told(SecretId)

    def _told(self, name: str) -> dict:
        return {"ARN": f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{name}-madeup",
                "Name": name, "VersionId": f"{len(self.secrets[name]['versions']):032d}"}

    def get_secret_value(self, SecretId):
        for stack in self.stacks:
            if (SecretId in [name for name, _ in stack["_parts"].values()]
                    and stack["StackStatus"] != "DELETE_COMPLETE"):
                [address] = [each["ParameterValue"] for each in stack["Parameters"]
                             if each["ParameterKey"] == "DatabaseAddress"]
                return {"SecretString": address, "CreatedDate": stack["_written"]}
        return {"SecretString": self._secret(SecretId)["versions"][-1], **self._told(SecretId)}

    def describe_secret(self, SecretId):
        return {"Name": SecretId, "Tags": _listed(self._secret(SecretId)["tags"])}

    def tag_resource(self, Tags=None, SecretId=None, resourceArn=None, tags=None):
        thing = self.secrets[SecretId] if SecretId else (
            self.registries[resourceArn.rpartition("/")[2]])
        thing["tags"] |= _tags(Tags or tags)

    def delete_secret(self, SecretId, ForceDeleteWithoutRecovery):
        assert ForceDeleteWithoutRecovery
        del self.secrets[SecretId]

    # --- Certificates, which each Region has for itself.

    def list_certificates(self, CertificateStatuses, Includes=None, NextToken=None):
        kinds = (Includes or {}).get("keyTypes", ["RSA_1024", "RSA_2048"])
        return _pages([
            {"CertificateArn": arn, "DomainName": names[0], "SubjectAlternativeNameSummaries": names}
            for (region, arn), (names, state, kind) in self.certificates.items()
            if region == self.region and state in CertificateStatuses and kind in kinds],
            NextToken, "NextToken", "CertificateSummaryList")

    # --- Its registry.

    def _registry(self, name: str) -> dict:
        if name not in self.registries:
            raise Refused("RepositoryNotFoundException")
        return {"repositoryName": name, "repositoryUri": f"{REGISTRY}/{name}",
                "repositoryArn": f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/{name}"}

    def describe_repositories(self, repositoryNames):
        return {"repositories": [self._registry(name) for name in repositoryNames]}

    def create_repository(self, repositoryName, tags):
        self.registries[repositoryName] = {"tags": _tags(tags), "rule": ""}
        return {"repository": self._registry(repositoryName)}

    def get_lifecycle_policy(self, repositoryName):
        if not self.registries[repositoryName]["rule"]:
            raise Refused("LifecyclePolicyNotFoundException")
        return {"lifecyclePolicyText": self.registries[repositoryName]["rule"]}

    def put_lifecycle_policy(self, repositoryName, lifecyclePolicyText):
        self.registries[repositoryName]["rule"] = lifecyclePolicyText

    def describe_images(self, repositoryName, imageIds):
        uri = self._registry(repositoryName)["repositoryUri"]
        if f"{uri}:{imageIds[0]['imageTag']}" not in self.pushed():
            raise Refused("ImageNotFoundException")
        return {"imageDetails": [{"imageTags": [imageIds[0]["imageTag"]]}]}

    def list_tags_for_resource(self, resourceArn):  # the registry's and the logs'
        name = resourceArn.partition(":log-group:")[2]
        if name:
            return {"tags": self.logs[name]}
        return {"tags": _listed(self.registries[resourceArn.rpartition("/")[2]]["tags"])}

    def get_authorization_token(self):
        return {"authorizationData": [
            {"authorizationToken": base64.b64encode(f"AWS:{PASSWORD}".encode()).decode()}]}

    def delete_repository(self, repositoryName, force):
        assert force
        del self.registries[repositoryName]

    # --- Networks.

    def describe_vpcs(self, Filters, NextToken=None):
        [asked] = Filters
        key = asked["Name"].removeprefix("tag:")
        return _pages([{"VpcId": name, "Tags": _listed(each["tags"])}
                       for name, each in self.networks.items()
                       if each["tags"].get(key) in asked["Values"]], NextToken, "NextToken", "Vpcs")

    def describe_subnets(self, Filters):
        [asked] = Filters
        return {"Subnets": [{"SubnetId": each} for name in asked["Values"]
                            for each in self.networks[name]["subnets"]]}

    def describe_security_groups(self, Filters):
        [asked] = Filters
        return {"SecurityGroups": [
            {"GroupId": each, "GroupName": "default" if number else "made-up"}
            for name in asked["Values"]
            for number, each in enumerate(self.networks[name]["groups"])]}

    def _part(self, kind: str, part: str) -> None:
        [network] = [each for each in self.networks.values() if part in each[kind]]
        if network["held"]:
            raise Refused("DependencyViolation")
        network[kind].remove(part)

    def delete_subnet(self, SubnetId):
        self._part("subnets", SubnetId)

    def delete_security_group(self, GroupId):
        self._part("groups", GroupId)

    def delete_vpc(self, VpcId):
        network = self.networks[VpcId]
        if network["subnets"] or len(network["groups"]) > 1:
            raise Refused("DependencyViolation")
        del self.networks[VpcId]

    # --- Buckets, logs, schedules and the sign-in service.

    def list_buckets(self, Prefix, BucketRegion, ContinuationToken=None):
        return _pages([{"Name": name} for name in self.buckets if name.startswith(Prefix)],
                      ContinuationToken, "ContinuationToken", "Buckets")

    def create_bucket(self, Bucket, CreateBucketConfiguration):
        if CreateBucketConfiguration.get("LocationConstraint") == "us-east-1":
            raise Refused("InvalidLocationConstraint")
        self.buckets[Bucket] = {
            "tags": _tags(CreateBucketConfiguration["Tags"]), "files": [], "held": {}}

    def put_object(self, Bucket, Key, Body, **_):
        self.buckets[Bucket]["files"].append(Key)
        self.buckets[Bucket]["held"][Key] = Body.getvalue()

    def get_bucket_tagging(self, Bucket):
        if not self.buckets[Bucket]["tags"]:
            raise Refused("NoSuchTagSet")
        return {"TagSet": _listed(self.buckets[Bucket]["tags"])}

    def list_object_versions(self, Bucket, EncodingType):
        return {"Versions": [{"Key": key, "VersionId": "null"}
                             for key in self.buckets[Bucket]["files"]]}

    def delete_objects(self, Bucket, Delete):
        for each in Delete["Objects"]:
            self.buckets[Bucket]["files"].remove(each["Key"])

    def delete_bucket(self, Bucket):
        if self.buckets[Bucket]["files"]:
            raise Refused("BucketNotEmpty")
        del self.buckets[Bucket]

    def describe_log_groups(self, logGroupNamePrefix, nextToken=None):
        return _pages([
            {"logGroupName": name,
             "logGroupArn": f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{name}"}
            for name in self.logs if name.startswith(logGroupNamePrefix)],
            nextToken, "nextToken", "logGroups")

    def filter_log_events(self, logGroupName, startTime, filterPattern):
        [began, *_] = [event["Timestamp"] for event in self.stacks[-1]["_events"]
                       if event["ResourceStatus"].endswith("IN_PROGRESS")]
        assert startTime == int(began.timestamp() * 1000)
        return {"events": [{"message": line} for line in self.lines
                           if "FunctionLog" in logGroupName and filterPattern.strip('"') in line]}

    def delete_log_group(self, logGroupName):
        del self.logs[logGroupName]

    def list_schedules(self, GroupName, NextToken=None):
        return _pages([{"Name": name} for name in self.schedules], NextToken, "NextToken",
                      "Schedules")

    def get_schedule(self, Name):
        return {"Name": Name, "Target": {"Arn": "arn:aws:scheduler:::aws-sdk:sqs:sendMessage",
                                         "RoleArn": self.schedules[Name]}}

    def delete_schedule(self, Name, ClientToken):
        del self.schedules[Name]

    def update_service(self, cluster, service, forceNewDeployment):
        assert forceNewDeployment
        if not self.falls_back:
            self.tasks = [self.now()]
        self.falls_back = False

    def list_tasks(self, cluster, serviceName):
        return {"taskArns": [str(number) for number, _ in enumerate(self.tasks)]}

    def describe_tasks(self, cluster, tasks):
        return {"tasks": [{"taskArn": each, "createdAt": self.tasks[int(each)]} for each in tasks]}

    def describe_services(self, cluster, services):
        return {"services": [{"serviceName": services[0], "status": "ACTIVE", "runningCount": 1,
                              "desiredCount": 1, "deployments": [{"id": "one"}]}]}


#: Stands for docker and uv: writes down how it was called, and answers as the file beside it says.
TOOL = """#!{python}
import json, os, sys
from pathlib import Path
here, name = Path(__file__).parent, Path(__file__).name
said = json.loads((here / "says.json").read_text())
typed = sys.stdin.read() if "--password-stdin" in sys.argv else ""
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps({{"argv": [name, *sys.argv[1:]], "typed": typed,
                             "env": dict(os.environ)}}) + "\\n")
for words, (code, text) in said.items():
    if words in " ".join([name, *sys.argv[1:]]):
        print(text)
        sys.exit(code)
"""


class Tools:
    """The made-up docker and uv in a folder of their own."""

    def __init__(self, there: Path, python: str) -> None:
        self.there = there
        for name in ("docker", "uv"):
            (there / name).write_text(TOOL.format(python=python))
            (there / name).chmod(0o755)
        self.answer({})

    def answer(self, said: dict[str, tuple[int, str]]) -> None:
        """What a call that contains these words ends with, and prints."""
        (self.there / "says.json").write_text(json.dumps(said))

    def calls(self, *starts: str) -> list[dict]:
        log = self.there / "calls.jsonl"
        made = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [each for each in made if each["argv"][:len(starts)] == list(starts)]

    def pushed(self) -> list[str]:
        return [each["argv"][2] for each in self.calls("docker", "push")]
