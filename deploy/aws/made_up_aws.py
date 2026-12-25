"""An AWS account in memory, below the library's last step: its clients, checks, waiters and pages
are real, and what is answered must have the shape AWS documents. No network."""

import base64
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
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


def _tags(given: list[dict]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in given}


def _listed(tags: dict[str, str]) -> list[dict]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


class Account:
    """`changes` names every call that changes something, in order, with what it was given."""

    def __init__(self, pushed: Callable[[], list[str]]) -> None:
        self.pushed = pushed  # the images that the made-up docker has sent
        self.changes: list[tuple[str, dict]] = []
        self.stacks: list[dict] = []
        self.secrets: dict[str, dict] = {}
        self.registries: dict[str, dict] = {}
        self.buckets: dict[str, dict] = {}
        self.logs: dict[str, dict] = {}
        self.schedules: dict[str, str] = {}  # with the role of each
        self.fails: list[tuple[str, str]] = []  # what goes wrong in the next stack, and why
        self.lines: list[str] = []  # what the functions wrote into their log
        self.stays = ""  # the state the next deletion of a stack ends in, when it fails

    def session(self, region_name: str | None = None) -> boto3.Session:
        core = botocore.session.get_session()
        core.set_credentials("made-up", "made-up")
        given: dict[str, dict] = {}

        def remember(params, model, **_):
            given[model.name] = dict(params)

        def answer(model, **_):
            ask = given.pop(model.name)
            name = re.sub(r"(?<!^)(?=[A-Z])", "_", model.name).lower()
            if not re.match("get|list|describe", name):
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

    def _check(self, template: str, given: list[dict]) -> None:
        if len(template.encode()) > 51_200:
            raise Refused("ValidationError", "Member must have length less than or equal to 51200")
        asked = json.loads(template)["Parameters"]
        values = {each["ParameterKey"]: each["ParameterValue"] for each in given}
        assert set(values) <= set(asked)
        assert {name for name, each in asked.items() if "Default" not in each} <= set(values)
        assert values.get("Mode", "live") in asked["Mode"]["AllowedValues"]

    def create_stack(self, StackName, TemplateBody, Parameters, Tags, ClientRequestToken,
                     Capabilities):
        self._check(TemplateBody, Parameters)
        try:
            self._stack(StackName)
        except Refused:
            pass
        else:
            raise Refused("AlreadyExistsException")
        number = len(self.stacks) + 1
        stack = {"StackName": StackName, "CreationTime": NOW, "Tags": Tags,
                 "StackId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{StackName}/{number}",
                 "Parameters": Parameters, "_template": TemplateBody, "_events": []}
        self.stacks.append(stack)
        ends = f"MADEUP{number}"
        stack["_parts"] = {logical: (
            f"{StackName}-{logical}-{ends}" if kind != "AWS::S3::Bucket"
            else f"{StackName}-{logical}-{ends}".lower(), kind) for logical, kind in {
                **KEPT, "DatabaseAddressSecretFE9D867B": "AWS::SecretsManager::Secret",
                "ClusterEB0386A7": "AWS::ECS::Cluster",
                "SignInService4756C22B": "AWS::ECS::Service"}.items()}
        tags = _tags(Tags) | {"aws:cloudformation:stack-name": StackName}
        for logical, (name, kind) in stack["_parts"].items():
            if kind == "AWS::Logs::LogGroup":
                self.logs[name] = {**tags}
            elif kind == "AWS::S3::Bucket" and not self.fails:
                self.buckets[name] = {"tags": {**tags}, "files": ["a", "b"]}
            self._event(stack, logical, "CREATE_COMPLETE", ClientRequestToken)
        return self._end(stack, "CREATE", "ROLLBACK_COMPLETE", ClientRequestToken)

    def update_stack(self, StackName, TemplateBody, Parameters, Tags, ClientRequestToken,
                     Capabilities):
        self._check(TemplateBody, Parameters)
        stack = self._stack(StackName)
        if stack["StackStatus"] == "ROLLBACK_COMPLETE":
            raise Refused("ValidationError", "in ROLLBACK_COMPLETE it can not be updated.")
        if (TemplateBody, Parameters, Tags) == (
                stack["_template"], stack["Parameters"], stack["Tags"]):
            self.changes.pop()
            raise Refused("ValidationError", "No updates are to be performed.")
        if not self.fails:
            stack |= {"_template": TemplateBody, "Parameters": Parameters, "Tags": Tags}
        return self._end(stack, "UPDATE", "UPDATE_ROLLBACK_COMPLETE", ClientRequestToken)

    def _event(self, stack: dict, logical: str, status: str, token: str, reason: str = "") -> None:
        physical, kind = stack["_parts"].get(logical, ("", "AWS::Lambda::Function"))
        stack["_events"].insert(0, {
            "StackId": stack["StackId"], "EventId": str(len(stack["_events"])), "Timestamp": NOW,
            "StackName": stack["StackName"], "LogicalResourceId": logical, "ResourceType": kind,
            "PhysicalResourceId": physical, "ResourceStatus": status,
            "ClientRequestToken": token, **({"ResourceStatusReason": reason} if reason else {})})

    def _end(self, stack: dict, did: str, undone: str, token: str) -> dict:
        for logical, reason in self.fails:
            self._event(stack, logical, f"{did}_FAILED", token, reason)
        stack["StackStatus"] = undone if self.fails else f"{did}_COMPLETE"
        self.fails = []
        door = "https://made-up.lambda-url.on.aws/"
        sign_in = "[identity.managed]\n" + "".join(
            f'{name}_url = "{API}/{name.replace("_", "-")}"\n'
            for name in ("kratos_admin", "kratos_public", "keto_read", "keto_write"))
        stack["Outputs"] = [{"OutputKey": key, "OutputValue": value} for key, value in {
            "PublicDoorAddress": door, "SignInToml": sign_in,
            "TelegramAddress": "https://events.lambda-url.on.aws/telegram"}.items()]
        return {"StackId": stack["StackId"]}

    def list_stack_resources(self, StackName):
        return {"StackResourceSummaries": [
            {"LogicalResourceId": logical, "PhysicalResourceId": name, "ResourceType": kind,
             "LastUpdatedTimestamp": NOW, "ResourceStatus": "CREATE_COMPLETE"}
            for logical, (name, kind) in self._stack(StackName)["_parts"].items()]}

    def describe_stack_events(self, StackName):
        return {"StackEvents": self._stack(StackName)["_events"]}

    def delete_stack(self, StackName, ClientRequestToken):
        stack = self._stack(StackName)
        stack["StackStatus"], self.stays = self.stays or "DELETE_COMPLETE", ""
        if stack["StackStatus"] == "DELETE_FAILED":
            self._event(stack, "GatewayLink", "DELETE_FAILED", ClientRequestToken, "still in use")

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
                return {"SecretString": address}
        return {"SecretString": self._secret(SecretId)["versions"][-1], **self._told(SecretId)}

    def describe_secret(self, SecretId):
        return {"Name": SecretId, "Tags": _listed(self._secret(SecretId)["tags"])}

    def delete_secret(self, SecretId, ForceDeleteWithoutRecovery):
        assert ForceDeleteWithoutRecovery
        del self.secrets[SecretId]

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

    # --- Buckets, logs, schedules and the sign-in service.

    def list_buckets(self, Prefix, BucketRegion):
        return {"Buckets": [{"Name": name} for name in self.buckets if name.startswith(Prefix)]}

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

    def describe_log_groups(self, logGroupNamePrefix):
        return {"logGroups": [
            {"logGroupName": name,
             "logGroupArn": f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{name}"}
            for name in self.logs if name.startswith(logGroupNamePrefix)]}

    def filter_log_events(self, logGroupName, startTime, filterPattern):
        assert startTime == int(NOW.timestamp() * 1000)
        wanted = re.findall(r'\?"([^"]+)"', filterPattern)
        return {"events": [{"message": line} for line in self.lines
                           if "FunctionLog" in logGroupName and any(w in line for w in wanted)]}

    def delete_log_group(self, logGroupName):
        del self.logs[logGroupName]

    def list_schedules(self, GroupName):
        return {"Schedules": [{"Name": name} for name in self.schedules]}

    def get_schedule(self, Name):
        return {"Name": Name, "Target": {"Arn": "arn:aws:scheduler:::aws-sdk:sqs:sendMessage",
                                         "RoleArn": self.schedules[Name]}}

    def delete_schedule(self, Name, ClientToken):
        del self.schedules[Name]

    def update_service(self, cluster, service, forceNewDeployment):
        assert forceNewDeployment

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
