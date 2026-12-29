"""Brings Nora up on AWS, takes her down, or says what is there: `make aws-up`, `aws-down` and
`aws-status`. What each needs is in README.md. Every step looks first at what is there, so the same
command goes on after a failure."""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path
from secrets import token_hex

import boto3
from botocore.exceptions import BotoCoreError, ClientError, WaiterError

from aws_lists import MODE_TAG, STACK_TAG, listed, made_for, mode_of, outputs_of, plain, values_of
from computer_place import COMPUTER_ZONES, NETWORK, taken_down
from own_domain import (
    CERTIFICATES_IN,
    RECORD_IN_THE_WAY,
    WHY_IN_THE_WAY,
    certificate_for,
    how_to_ask,
    passkeys_are_lost,
    record,
    record_is_left,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FILES = ("config.toml", "identity.toml", "policy.toml", "secret.toml")
#: Stacks in these states hold nothing: AWS undid their first try, and they can only be deleted.
FAILED_FIRST = ("ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "CREATE_FAILED")
KEPT_IMAGES = json.dumps({"rules": [{
    "rulePriority": 1, "action": {"type": "expire"}, "selection": {
        "tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": 5}}]})


class Stopped(Exception):
    """Why it goes no further, in words for whoever typed the command."""


@dataclass(frozen=True)
class Left:
    """Something that AWS keeps when the stack is deleted."""

    what: str
    name: str
    mode: str
    delete: Callable[[], object]


#: What it is, its name, its tags, and how to delete it.
Found = tuple[str, str, dict[str, str], Callable[[], object]]


def say(text: str) -> None:
    print(text, flush=True)  # Docker writes to the same terminal


def run(*command: str, **more) -> str:
    """The command's output where it is captured. Nothing secret may be in `command`."""
    try:
        return subprocess.run(command, cwd=ROOT, check=True, text=True, **more).stdout or ""
    except FileNotFoundError:
        raise Stopped(f"This needs {command[0]}, which is not installed.") from None
    except subprocess.CalledProcessError as exc:
        raise Stopped(f"{exc.stderr or ''}`{' '.join(command[:3])}` failed.") from None


def write_template() -> str:
    """What app.py writes. It leaves nothing behind."""
    with tempfile.TemporaryDirectory() as there:
        subprocess.run([sys.executable, HERE / "app.py"], cwd=there, check=True)
        return (Path(there) / "cdk.out/Nora.template.json").read_text()


def copied(dockerfile: Path, context: Path) -> list[Path]:
    """What a Dockerfile takes from its folder, itself and its list of exceptions included."""
    lines = re.sub(r"\\\n", " ", dockerfile.read_text()).splitlines()
    words = [line.split()[1:-1] for line in lines
             if line.startswith("COPY ") and "--from=" not in line]
    ignored = [context / ".dockerignore", dockerfile.with_name("Dockerfile.dockerignore")]
    return [dockerfile, *(path for path in ignored if path.exists()),
            *(context / word for line in words for word in line if not word.startswith("--"))]


def fingerprint(paths: list[Path], *more: str, root: Path = ROOT) -> str:
    """Changes when a file does that git tracks or would, committed or not."""
    listed = run("git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                 "--exclude-standard", "--", *map(str, paths), capture_output=True)
    seen = hashlib.sha256("\n".join(more).encode())
    for name in sorted(set(listed.split("\0")) - {""}):
        path = root / name
        if path.is_file():  # git still lists one that was deleted
            held = hashlib.sha256(path.read_bytes()).hexdigest()
            seen.update(f"\n{name} {os.access(path, os.X_OK)} {held}".encode())
    return seen.hexdigest()[:16]


class Installation:
    """One stack, and what belongs to it, in the account and Region of `session`."""

    def __init__(
        self, session: boto3.Session, given: Mapping[str, str], address: str = "",
        template: Callable[[], str] = write_template,
    ) -> None:
        self.given, self.address, self.template = given, address, template
        self.name = given.get("STACK") or "Nora"
        # With a longer one AWS cuts the names it makes short, and what belongs to it is not found.
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,17}", self.name):
            raise Stopped("STACK is at most 18 letters, digits and hyphens, a letter first.")
        if given.get("MODE", "") not in ("", "live", "test"):
            raise Stopped("MODE is live or test.")
        if not session.region_name:
            raise Stopped("Say where: REGION=ap-southeast-1, for example.")
        self.region = session.region_name
        self.repository, self.secret = self.name.lower(), f"{self.name.lower()}-files"
        self.aws = {name: session.client(name) for name in (
            "sts", "cloudformation", "ecr", "ecs", "logs", "s3", "scheduler", "secretsmanager")}
        self.certificates = session.client("acm", region_name=CERTIFICATES_IN)
        self.buckets, self.networks = session.resource("s3"), session.resource("ec2").vpcs
        self.stacks = self.aws["cloudformation"]

    # --- What is there.

    def where(self) -> None:
        account = self.aws["sts"].get_caller_identity()["Account"]
        say(f"AWS account {account}, Region {self.region}, stack {self.name}.")

    def stack(self) -> dict | None:
        try:
            found = self.stacks.describe_stacks(StackName=self.name)["Stacks"][0]
        except ClientError as exc:
            if "does not exist" in str(exc):
                return None
            raise
        if found["StackStatus"] == "REVIEW_IN_PROGRESS":
            raise Stopped("This stack was begun by hand and never made. Delete it in the "
                          "CloudFormation console, then type the same command again.")
        if "NoraFiles" not in values_of(found):
            raise Stopped("The stack of this name is not one of Nora's. Say another name, "
                          "STACK=NoraTest, for example.")
        return found

    def part(self, starts: str, kind: str) -> str:
        """AWS's own name for the one part of the stack that is meant."""
        pages = self.stacks.get_paginator("list_stack_resources").paginate(StackName=self.name)
        [found] = [each["PhysicalResourceId"] for page in pages
                   for each in page["StackResourceSummaries"]
                   if each["LogicalResourceId"].startswith(starts) and each["ResourceType"] == kind]
        return found

    def held(self) -> str | None:
        """The four files as the secret has them now."""
        try:
            return self.aws["secretsmanager"].get_secret_value(SecretId=self.secret)["SecretString"]
        except self.aws["secretsmanager"].exceptions.ResourceNotFoundException:
            return None

    def held_address(self) -> dict:
        """The database's address as the stack has it, and when that was written."""
        return self.aws["secretsmanager"].get_secret_value(SecretId=self.part(
            "DatabaseAddressSecret", "AWS::SecretsManager::Secret"))

    def has_image(self, tag: str) -> bool:
        ecr = self.aws["ecr"]
        try:
            ecr.describe_images(repositoryName=self.repository, imageIds=[{"imageTag": tag}])
        except (ecr.exceptions.RepositoryNotFoundException,
                ecr.exceptions.ImageNotFoundException):
            return False
        return True

    def left(self) -> Iterator[Left]:
        """What stays without the stack. A thing counts when it has the name AWS or `up` gives it,
        and no tag of another stack. Without a tag that says test it counts as live."""
        for what, name, tags, delete in (
                *self.kept_buckets(), *self.kept_secret(), *self.kept_images(), *self.kept_logs(),
                *self.kept_networks()):
            if self.is_mine(tags):
                yield Left(what, name, tags.get(MODE_TAG, "live"), delete)

    def is_mine(self, tags: Mapping[str, str]) -> bool:
        return made_for(tags) in ("", self.name)

    def claim(self) -> None:
        """Take over for live what `up` once made for a test: `down` deletes unasked what is
        tagged test. Never the other way. What the stack itself makes has the stack's own tags."""
        live = listed({MODE_TAG: "live"})
        for _, _, tags, _ in self.kept_secret():
            if self.is_mine(tags) and tags.get(MODE_TAG) == "test":
                self.aws["secretsmanager"].tag_resource(SecretId=self.secret, Tags=live)
        for _, _, tags, _ in self.kept_images():
            if self.is_mine(tags) and tags.get(MODE_TAG) == "test":
                [found] = self.aws["ecr"].describe_repositories(
                    repositoryNames=[self.repository])["repositories"]
                self.aws["ecr"].tag_resource(resourceArn=found["repositoryArn"], tags=live)

    def kept_buckets(self) -> Iterator[Found]:
        starts = f"{self.name.lower()}-"
        for page in self.aws["s3"].get_paginator("list_buckets").paginate(
                Prefix=starts, BucketRegion=self.region):
            for bucket in (self.buckets.Bucket(each["Name"]) for each in page["Buckets"]):
                passing = re.fullmatch(rf"{starts}template-[0-9a-f]{{16}}", bucket.name)
                if not passing and not re.match(rf"{starts}files[0-9a-f]{{8}}-", bucket.name):
                    continue
                try:
                    tags = plain(bucket.Tagging().tag_set)
                except ClientError as exc:
                    if exc.response["Error"]["Code"] != "NoSuchTagSet":
                        raise
                    tags = {}
                if passing:  # nothing of hers is in it, so `down` deletes it in live too
                    what, tags = "a template that `up` left, in the bucket", tags | {
                        MODE_TAG: "test"}
                else:
                    what = "her files, in the bucket"
                yield what, bucket.name, tags, lambda bucket=bucket: emptied(bucket)

    def kept_secret(self) -> Iterator[Found]:
        secrets = self.aws["secretsmanager"]
        try:
            found = secrets.describe_secret(SecretId=self.secret)
        except secrets.exceptions.ResourceNotFoundException:
            return
        if "DeletedDate" not in found:
            yield ("her four files and the key that opens the others, in the secret", self.secret,
                   plain(found.get("Tags", [])), lambda: secrets.delete_secret(
                       SecretId=self.secret, ForceDeleteWithoutRecovery=True))

    def kept_images(self) -> Iterator[Found]:
        ecr = self.aws["ecr"]
        try:
            [found] = ecr.describe_repositories(repositoryNames=[self.repository])["repositories"]
        except ecr.exceptions.RepositoryNotFoundException:
            return
        tags = plain(ecr.list_tags_for_resource(resourceArn=found["repositoryArn"])["tags"])
        yield "her images, in the registry", self.repository, tags, lambda: ecr.delete_repository(
            repositoryName=self.repository, force=True)

    def kept_logs(self) -> Iterator[Found]:
        logs = self.aws["logs"]
        for page in logs.get_paginator("describe_log_groups").paginate(
                logGroupNamePrefix=f"{self.name}-"):
            for group in page["logGroups"]:
                name = group["logGroupName"]
                if re.match(rf"{self.name}-(SignIn|Function)Log[0-9A-F]{{8}}-", name):
                    tags = logs.list_tags_for_resource(resourceArn=group["logGroupArn"])["tags"]
                    yield "a log, in the group", name, tags, lambda name=name: (
                        logs.delete_log_group(logGroupName=name))

    def kept_networks(self) -> Iterator[Found]:
        """Her computer's, which holds nothing: `down` deletes it in live too."""
        for network in self.networks.filter(
                Filters=[{"Name": "tag:Name", "Values": [f"{self.name} computer"]}]):
            tags = plain(network.tags)
            if made_for(tags) == self.name:  # anybody may have given theirs this name
                yield (NETWORK, network.id, tags | {MODE_TAG: "test"},
                       lambda network=network: taken_down(network))

    def network_in_use(self) -> str:
        """The one of the computer that the stack has now, if it has one."""
        if not self.stack():
            return ""
        pages = self.stacks.get_paginator("list_stack_resources").paginate(StackName=self.name)
        return next((each["PhysicalResourceId"] for page in pages
                     for each in page["StackResourceSummaries"]
                     if each["LogicalResourceId"] == "Nowhere"
                     and not each["ResourceStatus"].startswith("DELETE")), "")

    # --- Up.

    def up(self) -> None:
        self.where()
        stack = self.stack()
        for what, name, tags, _ in (*self.kept_secret(), *self.kept_images()):
            if not self.is_mine(tags):  # names in small letters: Nora's and nora's are the same
                raise Stopped(f"The name {name} is taken by another stack, {made_for(tags)}, "
                              f"for {what}. Say another STACK.")
        files = self.files()
        zone = self.computer_zone(files)
        status = stack["StackStatus"] if stack else ""
        made_as = mode_of(stack) if stack else ""
        if status.endswith("IN_PROGRESS") or status.startswith("DELETE"):
            raise Stopped(
                f"AWS says {status} of this stack. When it is being changed, wait and look with "
                "`make aws-status`. When its deletion failed, end that with `make aws-down`.")
        if status == "UPDATE_ROLLBACK_FAILED":
            raise Stopped("AWS could not undo an update. In the CloudFormation console choose "
                          "`Continue update rollback`, and if that fails again, skip `Schema` in its "
                          "advanced options. Then type the same command again.")
        first = not stack or status in FAILED_FIRST
        # A first try that failed made nothing that could have a mode.
        mode = self.given.get("MODE") or ("live" if first else made_as)
        if not first and mode != made_as:
            raise Stopped(
                f"This stack was made as {made_as} and stays so. For another beside it, "
                "with a PostgreSQL of its own, say STACK=NoraTest, for example.")
        template = self.template()
        asked = json.loads(template)["Parameters"]
        own, renamed = self.own_domain(asked["Domain"], {} if first else stack)
        moved = self.find_address(asked["DatabaseAddress"], first) or renamed
        tag, bases = self.image_tag()
        ready = self.has_image(tag)
        if not ready:
            run("docker", "version", capture_output=True)
        checked = self.in_her_environment(
            "deploy/aws/check_files.py", str(self.folder()), self.region)
        if checked.stdout.strip():
            say(checked.stdout.strip())
        self.hand_over("plan")

        say(f"Mode: {mode}. The checks are done; from here on AWS is changed.")
        tags = {STACK_TAG: self.name, MODE_TAG: mode}
        if mode == "live":
            self.claim()
        image = f"{self.registry(tags)}:{tag}"
        if ready:
            say(f"Image: {tag} is there already.")
        else:
            self.build(image, bases)
        arn, version = self.write_files(files, tags, again=moved)
        if stack and first:
            say("Stack: the first try failed, so it is deleted and made again.")
            self.delete(stack)
        looked_at = self.delete_unused_networks()  # there may be no room for another
        self.deploy(template, first, tags, {
            "DatabaseAddress": self.address, "ImageUri": image, "NoraFiles": arn,
            "FilesVersion": version, "Mode": mode, "ComputerZone": zone, **own})
        self.delete_unused_networks(but=looked_at)  # the one of a computer that was switched off
        self.start_sign_in_anew()
        outputs = outputs_of(self.stack() or {})
        sign_in = tomllib.loads(outputs["SignInToml"])["identity"]["managed"]
        self.hand_over("apply", sign_in)
        self.tell(outputs, sign_in)

    def start_sign_in_anew(self) -> None:
        """When it runs from before the database's address was last written, which it reads only as
        it starts. Asked of AWS each time, because an earlier `up` may have ended before this."""
        ecs, cluster, service = self.aws["ecs"], self.part("Cluster", "AWS::ECS::Cluster"), (
            self.part("SignIn", "AWS::ECS::Service"))
        written = self.held_address()["CreatedDate"]

        def running() -> list[bool]:
            """For each of its tasks, whether it started with this address."""
            tasks = ecs.list_tasks(cluster=cluster, serviceName=service)["taskArns"]
            return [task["createdAt"] > written for task in ecs.describe_tasks(
                cluster=cluster, tasks=tasks)["tasks"]] if tasks else []

        if all(running()):
            return
        say("Sign-in service: starting anew, because the database's address changed.")
        ecs.update_service(cluster=cluster, service=service, forceNewDeployment=True)
        with suppress(WaiterError):
            ecs.get_waiter("services_stable").wait(cluster=cluster, services=[service])
        # It is stable, too, when AWS gave up on the new one and went back to the old.
        now = running()
        if not now or not all(now):
            log = self.part("SignInLog", "AWS::Logs::LogGroup")
            raise Stopped("The sign-in service did not start with the database's new address. Why "
                          f"is in the log group {log} in CloudWatch. Then type the same command "
                          "again.")

    def files(self) -> str:
        """The four files as the secret holds them, once they are what AWS and she can take."""
        folder = self.folder()
        texts, read = {}, {}
        for name in FILES:
            try:
                lines = (folder / name).read_text().splitlines(keepends=True)
            except (OSError, UnicodeDecodeError):
                raise Stopped(f"{folder} has no {name} that can be read.") from None
            # Without what only a person reads: a secret holds 64 KB.
            texts[name] = "".join(line for line in lines if line.strip()[:1] not in ("", "#"))
            try:
                read[name] = tomllib.loads(texts[name])
            except tomllib.TOMLDecodeError:  # its words can hold a piece of the file
                raise Stopped(f"{name} is not valid TOML.") from None
        key = key_of(texts["secret.toml"])
        if not key:
            raise Stopped("secret.toml has no MEDIA_ENCRYPTION_KEY, and she does not start "
                          "without it. `openssl rand -base64 32` makes one.")
        for name, provider in read["config.toml"].get("providers", {}).items():
            if (provider.get("api") == "bedrock-converse"
                    and provider.get("region") != self.region):
                raise Stopped(f"config.toml: `region` in [providers.{name}] must be {self.region}, "
                              "because the stack lets her call models from there only.")
        held = json.dumps(texts)
        if len(held.encode()) > 65_536:
            raise Stopped("The four files are larger than the 64 KB that a secret holds.")
        before = self.held()
        if before and key_of(json.loads(before)["secret.toml"]) not in ("", key):
            raise Stopped(
                f"MEDIA_ENCRYPTION_KEY is not the one in the secret {self.secret}. Nobody could "
                "read her files on AWS any more. Put the old one back into secret.toml.")
        return held

    def computer_zone(self, files: str) -> str:
        """Where her computer is made, or nothing when config.toml does not switch it on."""
        config = tomllib.loads(json.loads(files)["config.toml"])
        if not config.get("computer", {}).get("enabled"):
            return ""
        if self.region not in COMPUTER_ZONES:
            raise Stopped(f"config.toml switches her computer on, and AWS has none in {self.region}. "
                          "Set `enabled = false` in [computer], or say another REGION.")
        return COMPUTER_ZONES[self.region]

    def folder(self) -> Path:
        if not self.given.get("FILES"):
            raise Stopped("Say where her four files are: FILES=../nora-files, for example.")
        return Path(self.given["FILES"]).expanduser().resolve()

    def own_domain(self, asked: dict, stack: dict) -> tuple[dict[str, str], bool]:
        """The web app's domain and its certificate: those given, else the stack's own. Whether the
        domain is another than the stack has."""
        before = {name: values_of(stack).get(name, "") for name in ("Domain", "Certificate")}
        domain = self.given.get("DOMAIN", "").lower()
        if not domain:
            return before, False
        if not re.fullmatch(asked["AllowedPattern"], domain) or len(domain) > asked["MaxLength"]:
            raise Stopped(f"DOMAIN {asked['ConstraintDescription']}")
        found = certificate_for(domain, self.certificates, before["Certificate"])
        if not found:
            raise Stopped(how_to_ask(domain))
        renamed = domain != before["Domain"]
        if stack and renamed:
            say(passkeys_are_lost(outputs_of(stack).get("PublicDoorAddress", "its old address"),
                                  f"https://{domain}"))
        return {"Domain": domain, "Certificate": found}, renamed

    def find_address(self, asked: dict, first: bool) -> bool:
        """The database's address: the one given, else the stack's own, else asked for. Whether it
        is another than the stack has."""
        before = "" if first else self.held_address()["SecretString"]
        self.address = self.address or before
        if not self.address:
            if not sys.stdin.isatty():
                raise Stopped("Put the database's address into DATABASE_ADDRESS.")
            self.address = getpass("The database's address, which is not shown: ").strip()
        if not re.fullmatch(asked["AllowedPattern"], self.address):
            raise Stopped(f"The database's address {asked['ConstraintDescription']}")
        return bool(before) and before != self.address

    def image_tag(self) -> tuple[str, dict[str, str]]:
        """A name for the image, from all that goes into it, and the ready images it is built on."""
        bases, paths = {}, copied(HERE / "Dockerfile", HERE)
        for name, dockerfile in (("NORA_IMAGE", ROOT / "Dockerfile"),
                                 ("PORTAL_IMAGE", ROOT / "deploy/portal/Dockerfile")):
            if self.given.get(name):
                bases[name] = self.given[name]
            else:
                paths += copied(dockerfile, ROOT)
        return fingerprint(paths, *(f"{name} {self.ready_image(image)}"
                                    for name, image in bases.items())), bases

    @staticmethod
    def ready_image(image: str) -> str:
        look = ("docker", "image", "inspect", "--format", "{{.Id}} {{.Architecture}}", image)
        try:
            found = run(*look, capture_output=True)
        except Stopped:
            run("docker", "pull", "--platform", "linux/arm64", image)
            found = run(*look, capture_output=True)
        made_for = found.split()[-1]
        if made_for != "arm64":
            raise Stopped(f"{image} is for {made_for}, and her functions need arm64.")
        return found.strip()

    def registry(self, tags: dict[str, str]) -> str:
        ecr = self.aws["ecr"]
        try:
            [found] = ecr.describe_repositories(repositoryNames=[self.repository])["repositories"]
        except ecr.exceptions.RepositoryNotFoundException:
            say(f"Registry: making {self.repository}.")
            found = ecr.create_repository(
                repositoryName=self.repository, tags=listed(tags))["repository"]
        try:
            ecr.get_lifecycle_policy(repositoryName=self.repository)
        except ecr.exceptions.LifecyclePolicyNotFoundException:
            ecr.put_lifecycle_policy(
                repositoryName=self.repository, lifecyclePolicyText=KEPT_IMAGES)
        return found["repositoryUri"]

    def build(self, image: str, bases: dict[str, str]) -> None:
        tag, host = image.rpartition(":")[2], image.partition("/")[0]
        for name, local, dockerfile in (
                ("NORA_IMAGE", "nora", "Dockerfile"),
                ("PORTAL_IMAGE", "nora-portal", "deploy/portal/Dockerfile")):
            if name not in bases:
                bases[name] = f"{local}:{tag}"
                say(f"Image: building {bases[name]}.")
                run("docker", "build", "--platform", "linux/arm64", "--network=host",
                    "-t", bases[name], "-f", dockerfile, ".")
        say(f"Image: building and sending {tag}.")
        run("docker", "build", "--platform", "linux/arm64", "--provenance=false",
            *(word for name, base in bases.items() for word in ("--build-arg", f"{name}={base}")),
            "-t", image, "deploy/aws")
        [given] = self.aws["ecr"].get_authorization_token()["authorizationData"]
        user, _, password = base64.b64decode(given["authorizationToken"]).decode().partition(":")
        try:
            run("docker", "login", "--username", user, "--password-stdin", host, input=password,
                capture_output=True)
            run("docker", "push", image)
        finally:  # Docker keeps the password, on some machines in a plain file
            run("docker", "logout", host, capture_output=True)

    def write_files(self, files: str, tags: dict[str, str], again: bool) -> tuple[str, str]:
        """The secret's address and the version that holds `files`. `again` writes them unchanged,
        because her functions read the addresses, the database's and the web app's, only when they get a
        new version."""
        secrets = self.aws["secretsmanager"]
        before = self.held()
        if before is None:
            say(f"Files: writing them into the new secret {self.secret}.")
            made = secrets.create_secret(
                Name=self.secret, SecretString=files, Tags=listed(tags))
        elif before != files or again:
            say(f"Files: writing a new version of the secret {self.secret}.")
            made = secrets.put_secret_value(SecretId=self.secret, SecretString=files)
        else:
            say("Files: unchanged.")
            made = secrets.get_secret_value(SecretId=self.secret)
        return made["ARN"], made["VersionId"]

    @contextmanager
    def sent(self, template: str, tags: dict[str, str]) -> Iterator[str]:
        """An address of the template, in a private bucket that is there for the one call that names
        it. Given in the call itself, a template may have 51,200 bytes; from a bucket, 1 MB."""
        bucket = self.buckets.Bucket(f"{self.name.lower()}-template-{token_hex(8)}")
        # AWS takes no name for the first of its Regions.
        where = {} if self.region == "us-east-1" else {"LocationConstraint": self.region}
        bucket.create(CreateBucketConfiguration={**where, "Tags": listed(tags)})
        try:
            bucket.put_object(Key="template.json", Body=template.encode())
            yield f"{self.aws['s3'].meta.endpoint_url}/{bucket.name}/template.json"
        finally:
            emptied(bucket)

    def deploy(
        self, template: str, first: bool, tags: dict[str, str], values: dict[str, str],
    ) -> None:
        change = self.stacks.create_stack if first else self.stacks.update_stack
        try:
            with self.sent(template, tags) as address:
                stack = change(
                    StackName=self.name, TemplateURL=address, Capabilities=["CAPABILITY_IAM"],
                    Tags=listed(tags), Parameters=[
                        {"ParameterKey": name, "ParameterValue": value}
                        for name, value in values.items()])["StackId"]
        except ClientError as exc:
            if "No updates are to be performed" not in str(exc):
                raise
            say("Stack: unchanged.")
            return
        say(f"Stack: AWS is {'making' if first else 'updating'} it. This takes many minutes. "
            f"To watch: https://{self.region}.console.aws.amazon.com/cloudformation")
        self.wait("stack_create_complete" if first else "stack_update_complete", stack)
        say("Stack: done.")

    def wait(self, until: str, stack: str) -> None:
        try:
            # Up to three hours: to undo or delete the network's link alone takes many minutes.
            self.stacks.get_waiter(until).wait(StackName=stack, WaiterConfig={"MaxAttempts": 360})
        except WaiterError:
            raise Stopped(self.why(stack)) from None

    def why(self, stack: str) -> str:
        """The first thing that went wrong, what her functions said then, and where the logs are."""
        status = self.stacks.describe_stacks(StackName=stack)["Stacks"][0]["StackStatus"]
        if status.endswith("IN_PROGRESS"):
            return "AWS has not finished. `make aws-status` says how far it is."
        last = []  # what AWS did last, newest first, back to where the stack itself began it
        for page in self.stacks.get_paginator("describe_stack_events").paginate(StackName=stack):
            last += page["StackEvents"]
            began = [number for number, event in enumerate(last)
                     if event.get("PhysicalResourceId") == stack and event["ResourceStatus"] in (
                         "CREATE_IN_PROGRESS", "UPDATE_IN_PROGRESS", "DELETE_IN_PROGRESS")]
            if began:
                last = last[:began[0] + 1]
                break
        failed = [
            f"{event['LogicalResourceId']}: {event.get('ResourceStatusReason', 'no reason given')}"
            for event in last if event["ResourceStatus"].endswith("FAILED")
            # What AWS stopped only because something else had failed.
            and "cancelled" not in event.get("ResourceStatusReason", "").lower()]
        since = int(last[-1]["Timestamp"].timestamp() * 1000)
        logs = [name for _, name, _, _ in self.kept_logs()]
        said = [line for name in logs if "-FunctionLog" in name for line in self.said(name, since)]
        return "\n".join([
            f"AWS could not finish. The first thing that failed:\n  {(failed or [status])[-1]}",
            *(["An account has room for 5 networks (VPCs) in a Region unless AWS allows it more. "
               "`make aws-status` names those of this stack. `make aws-up` deletes each that is not "
               "in use, once AWS lets go of it."]
              if "number of VPCs" in str(failed) else []),
            *([WHY_IN_THE_WAY] if RECORD_IN_THE_WAY in str(failed) else []),
            *(["What Nora's functions said:"] if said else []), *(f"  {line}" for line in said),
            *(["More is in these log groups in CloudWatch:"] if logs else []),
            *(f"  {name}" for name in logs), "Then run the same command again."])

    def said(self, log: str, since: int) -> list[str]:
        """Why a function did not start: the lines start.py and Nora end with, each once."""
        ask = self.aws["logs"].get_paginator("filter_log_events").paginate
        found = {}
        for line in (event["message"].strip()
                     for phrase in ('"not started:"', '"files could not be written:"')
                     for page in ask(logGroupName=log, startTime=since, filterPattern=phrase)
                     for event in page["events"]):
            with suppress(ValueError, TypeError, KeyError):  # start.py writes plain words
                line = json.loads(line)["message"]
            found[line] = None
        return list(found)[:3]

    def in_her_environment(
        self, script: str, *arguments: str, may_fail: bool = False, **more: str,
    ) -> subprocess.CompletedProcess:
        """One of her own scripts, which need her libraries. What it says is safe to print."""
        env = {name: value for name, value in os.environ.items()
               if name not in ("DATABASE_URL", "VIRTUAL_ENV")}
        try:
            ran = subprocess.run(
                ["uv", "run", "-q", "--locked", "python", script, *arguments], cwd=ROOT,
                env=env | more, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except FileNotFoundError:
            raise Stopped("This needs uv, which is not installed.") from None
        if ran.returncode and not may_fail:
            raise Stopped(ran.stdout.strip())
        return ran

    def hand_over(self, step: str, sign_in: Mapping[str, str] | None = None) -> None:
        """`plan` only reads the files. `apply` may be repeated: it knows what it has done."""
        given = [step, "--identity", str(self.folder() / "identity.toml"),
                 "--policy", str(self.folder() / "policy.toml")]
        env = {}
        if sign_in:
            address = self.address.partition("?")[0].partition("://")[2]
            env["DATABASE_URL"] = f"postgresql+asyncpg://{address}?sslmode=verify-full"
            given += ["--region", self.region]
            for name in ("kratos_admin_url", "keto_read_url", "keto_write_url"):
                given += [f"--{name.replace('_', '-')}", sign_in[name]]
        ran = self.in_her_environment(
            "scripts/managed_identity_handoff.py", *given, may_fail=True, **env)
        if ran.returncode and "different-import" in ran.stdout:
            say("People: nothing was handed over now. identity.toml or policy.toml is not, letter for "
                "letter, what the database's handover was begun with; a new comment is enough for "
                "that. Whether that handover finished is not known here. When she knows the people, "
                "there is nothing to do. When she does not, put both files back as they were then "
                "and type the same command again.")
        elif ran.returncode:
            raise Stopped(f"{ran.stdout}The people in identity.toml and policy.toml could not be "
                          "handed over. docs/engineering/managed-identity-handoff.md says more.")
        elif sign_in:
            say("People: handed over.")

    def tell(self, outputs: Mapping[str, str], sign_in: Mapping[str, str]) -> None:
        page = outputs["PublicDoorAddress"]
        say(f"""
Nora is up. The web app: {page}

Left for you, once; deploy/aws/README.md says how:{record(page, outputs["CloudFrontHost"])}
- Telegram's Allowed URL: {page}/self-service/methods/oidc/callback
- Telegram's webhook: {outputs['TelegramAddress']}
- The first admin and their first passkey, with these values:
  --region {self.region}
  --kratos-admin-url {sign_in['kratos_admin_url']}
  --kratos-public-url {sign_in['kratos_public_url']}
  --keto-read-url {sign_in['keto_read_url']}
  --keto-write-url {sign_in['keto_write_url']}""")

    # --- Down.

    def down(self) -> None:
        self.where()
        told = self.given.get("DELETE_DATA", "")
        if told and told != self.name:
            raise Stopped(f"To delete her data, say DELETE_DATA={self.name}. Nothing is deleted.")
        stack = self.stack()
        if stack:
            status = stack["StackStatus"]
            if status.endswith("IN_PROGRESS") and status != "DELETE_IN_PROGRESS":
                raise Stopped(f"AWS says {status}. Wait until it has finished, then try again.")
            if mode_of(stack) == "live":
                self.claim()
            say(f"Stack: deleting it. It was made as {mode_of(stack)}. This takes many minutes.")
            self.delete(stack)
            if domain := values_of(stack).get("Domain"):
                say(record_is_left(domain))
        else:
            say("Stack: there is none.")
        self.delete_schedules()
        left = list(self.left())
        kept = [each for each in left if each.mode != "test" and not told]
        self.delete_all(each for each in left if each not in kept)
        if kept:
            say("\nThese stay, and cost what they did:")
            for each in kept:
                say(f"- {each.what} {each.name}")
            say(f"To delete them for good: make aws-down REGION={self.region} STACK={self.name} "
                f"DELETE_DATA={self.name}")
        say("\nYour PostgreSQL was not touched: what Nora remembers, the people and their rights "
            "are still in it.")

    def delete_unused_networks(self, but: Iterable[str] = ()) -> list[str]:
        """Those that switching her computer off, or a try that failed, left of this stack. Gives
        back the names of all that it looked at."""
        kept = {self.network_in_use(), *but}
        those = [each for each in self.left() if each.what == NETWORK and each.name not in kept]
        self.delete_all(those)
        return [each.name for each in those]

    @staticmethod
    def delete_all(those: Iterable[Left]) -> None:
        """Deletes each, and names those that AWS does not let go yet."""
        for each in those:
            say(f"Deleting {each.what} {each.name}.")
            try:
                each.delete()
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "DependencyViolation":
                    raise
                say(f"AWS still holds {each.name}, for some hours after her computer was on. It is "
                    "empty and costs nothing. `make aws-up` or `make aws-down` deletes it later.")

    def delete(self, stack: dict) -> None:
        self.stacks.delete_stack(StackName=stack["StackId"])
        self.wait("stack_delete_complete", stack["StackId"])

    def delete_schedules(self) -> None:
        """What she set herself for later. Each names the stack's queue and role, which are gone,
        and the work stands in the database. nora/infra/work_queue.py names them."""
        scheduler = self.aws["scheduler"]
        for page in scheduler.get_paginator("list_schedules").paginate(GroupName="default"):
            for name in (each["Name"] for each in page["Schedules"]):
                if not re.search(r"-[0-9a-f]{32}-\d{8}T\d{4}$", name):
                    continue
                role = scheduler.get_schedule(Name=name)["Target"]["RoleArn"]
                if re.search(rf":role/{self.name}-SchedulesRole[0-9A-F]{{8}}-", role):
                    say(f"Deleting the schedule {name}.")
                    scheduler.delete_schedule(Name=name)

    def status(self) -> None:
        self.where()
        stack, left, used = self.stack(), list(self.left()), self.network_in_use()
        if stack:
            say(f"Stack: {stack['StackStatus']}, made as {mode_of(stack)}.")
            say(f"Image: {values_of(stack).get('ImageUri', 'none')}")
            if page := outputs_of(stack).get("PublicDoorAddress"):
                say(f"The web app: {page}")
        if left:
            say("Beside the stack:" if stack else "There is no stack. These stayed:")
            for each in left:
                say(f"- {each.what} {each.name}: " + ("in use, " if each.name == used else "") + (
                    "`make aws-down` deletes it" if each.mode == "test" else
                    "`make aws-down` leaves it"))
        if not stack and not left:
            say("Nothing of it is there.")


def emptied(bucket) -> None:
    """Deletes a bucket with all that is in it."""
    bucket.object_versions.delete()
    bucket.delete()


def key_of(secret_toml: str) -> str:
    """What her files are encrypted with, or nothing."""
    return tomllib.loads(secret_toml).get("credentials", {}).get("MEDIA_ENCRYPTION_KEY", "")


def main(command: str, sessions: Callable[..., boto3.Session] = boto3.Session,
         template: Callable[[], str] = write_template) -> None:
    # Taken out, so that no program this one starts is given it.
    address = os.environ.pop("DATABASE_ADDRESS", "")
    try:
        it = Installation(
            sessions(region_name=os.environ.get("REGION") or None), os.environ, address, template)
        {"up": it.up, "down": it.down, "status": it.status}[command]()
    except Stopped as exc:
        sys.exit(f"\n{exc}")
    except (BotoCoreError, ClientError) as exc:
        sys.exit(f"\nAWS: {exc}")
    except KeyboardInterrupt:
        sys.exit("\nStopped here. What AWS has begun goes on; the same command goes on from there.")


if __name__ == "__main__":
    main(sys.argv[1])
