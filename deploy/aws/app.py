"""Nora's AWS deployment, written as one CloudFormation template that needs nothing beside it."""

import hashlib
import json
import re
from pathlib import Path

import yaml
from aws_cdk import (
    Acknowledgment,
    App,
    ArnFormat,
    Aws,
    CfnCondition,
    CfnCustomResource,
    CfnOutput,
    CfnParameter,
    CfnTag,
    Duration,
    Fn,
    IResolvable,
    LegacyStackSynthesizer,
    RemovalPolicy,
    SecretValue,
    Stack,
    Validations,
)
from aws_cdk import aws_apigatewayv2 as gateway
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as functions
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_secretsmanager as secrets
from aws_cdk import aws_servicediscovery as discovery
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

app = App(outdir="cdk.out", analytics_reporting=False)
# The other synthesizers name roles or a bucket that only a bootstrapped account has.
stack = Stack(app, "Nora", synthesizer=LegacyStackSynthesizer(),
              suppress_template_indentation=True)

files = s3.Bucket(
    stack, "Files",
    block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
    enforce_ssl=True,
    removal_policy=RemovalPolicy.RETAIN_ON_UPDATE_OR_DELETE,  # but not if its first deploy fails
)
files.policy.apply_removal_policy(  # the rule that asks for TLS
    RemovalPolicy.RETAIN_ON_UPDATE_OR_DELETE)

# A bucket of the same name in somebody else's account is never used.
in_this_account = {"StringEquals": {"aws:ResourceAccount": stack.account}}


def rights(name: str, on_the_bucket: list[str], on_a_file: list[str]) -> iam.ManagedPolicy:
    """`on_the_bucket`, and `on_a_file` to what is in it. CDK's own grants give more."""
    return iam.ManagedPolicy(stack, name, statements=[
        iam.PolicyStatement(
            actions=on_the_bucket, resources=[files.bucket_arn], conditions=in_this_account),
        iam.PolicyStatement(
            actions=on_a_file, resources=[files.arn_for_objects("*")],
            conditions=in_this_account),
    ])


write = rights(
    "FilesWrite", ["s3:ListBucket", "s3:ListBucketMultipartUploads"],
    ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"])
door_files = rights(
    "FilesDoor", ["s3:ListBucket"],
    ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"])

CfnOutput(stack, "ConfigToml", value=f"""\
[media.rustfs]
enabled = true
region = "{stack.region}"
bucket = "{files.bucket_name}"
""", description="What goes into config.toml, in place of any [media.rustfs] already there.")
CfnOutput(stack, "WritePolicy", value=write.managed_policy_arn,
          description="Attach it to the role Nora runs as.")
CfnOutput(stack, "DoorPolicy", value=door_files.managed_policy_arn,
          description="Attach it to the role of the public door, if it has its own.")

# --- Sign-in: Ory Kratos and Keto, in one task that only signed calls reach.

ORY = Path(__file__).resolve().parents[1] / "ory"
# The first step needs psql and the public certificate authorities; this image has both.
POSTGRES = "postgres@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5"
NGINX = "nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"


def ory_image(service: str) -> str:
    """The image `deploy/ory/` pins, by its digest alone."""
    pinned = yaml.safe_load((ORY / "compose.yaml").read_text())["services"][service]["image"]
    return re.sub(r"^\$\{.*?\}|:v[\d.]+(?=@)", "", pinned)


def ory_settings(service: str) -> dict:
    """The settings of `deploy/ory/`, but for the database, which each start works out."""
    settings = yaml.safe_load((ORY / service / f"{service}.dev.yaml").read_text())
    del settings["dsn"]
    return settings


def short(path: str) -> str:
    """A file of `deploy/ory/` without its comments and the spaces it can do without."""
    text = (ORY / path).read_text()
    if path.endswith(".json"):
        return json.dumps(json.loads(text), separators=(",", ":"))
    # Every comment goes first: one that stayed would take in the line that is joined to it.
    code = "\n".join(line.strip() for line in re.sub(r"//.*", "", text).splitlines())
    return re.sub(r"\s*([:=>&{},()])\s*", r"\1", code)


LABEL = "[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"  # one part of a domain, between two dots
domain = CfnParameter(
    stack, "Domain", default="", max_length=253, allowed_pattern=rf"(({LABEL}\.)+(?!\d+$){LABEL})?",
    description="A domain of your own for the web app; empty for the address CloudFront gives.",
    constraint_description="must be a whole name in small letters, digits and hyphens, such as "
    "nora.example.org, without https:// and with nothing behind it.")
certificate = CfnParameter(
    stack, "Certificate", default="", allowed_pattern="(arn:.+:acm:us-east-1:.+)?",
    description="The ARN of a certificate for that domain, in us-east-1; empty without a domain.")
own_domain = CfnCondition(stack, "HasDomain", expression=Fn.condition_not(
    Fn.condition_equals(domain, "")))


def with_domain(there: object, otherwise: object = Aws.NO_VALUE) -> IResolvable:
    """`there` in a stack that has a domain of its own, and `otherwise` in one that has none."""
    return Fn.condition_if(own_domain.logical_id, there, otherwise)


# Where people open the web app: the installer's own domain, or else the address of CloudFront's
# distribution, made further down. A passkey belongs to its host for good.
cloudfront_host = Fn.get_att("WebApp", "DomainName").to_string()
portal_host = with_domain(domain.value_as_string, cloudfront_host).to_string()
portal = f"https://{portal_host}"

HELD = "file:///tmp/held"  # where a service's script puts the one file its settings name
kratos_settings = ory_settings("kratos")
kratos_settings["identity"]["schemas"][0]["url"] = HELD
kratos_settings["selfservice"]["methods"]["passkey"]["config"]["rp"] |= {
    "id": portal_host, "origins": [portal]}
keto_settings = ory_settings("keto")
keto_settings["namespaces"]["location"] = HELD

# Each role owns its own database and may open no other of the installer's. A password is set only
# when it does not work already, and in plain text over TLS, because Neon takes no hashed one.
PREPARE = """\
set -eu
verified='sslmode=verify-full&sslrootcert=system'
owner="${ADDRESS%%\\?*}?$verified"
psql -X -w -q -v ON_ERROR_STOP=1 "$owner" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', name) FROM (VALUES ('kratos'), ('keto')) AS service(name)
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = name)
\\gexec
GRANT kratos, keto TO CURRENT_USER;
SELECT format('CREATE DATABASE %I OWNER %I', name, name)
  FROM (VALUES ('kratos'), ('keto')) AS service(name)
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = name)
\\gexec
BEGIN;
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), rolname) FROM pg_roles
 WHERE rolcanlogin AND NOT rolsuper AND rolname NOT IN ('kratos', 'keto')
   AND has_database_privilege(rolname, current_database(), 'CONNECT')
\\gexec
REVOKE CONNECT ON DATABASE :"DBNAME", kratos, keto FROM PUBLIC;
COMMIT;
DO $$ BEGIN
  ASSERT NOT (SELECT bool_or(has_database_privilege(name, current_database(), 'CONNECT'))
                FROM (VALUES ('kratos'), ('keto')) AS service(name)),
    'the role in the address does not own the database in it';
END $$;
\\t
\\a
\\o /database/server
SELECT :'HOST' || ':' || :'PORT';
SQL
login() {
  psql -X -w -c 'SELECT 1' "postgresql://$1:$2@$(cat /database/server)/$1?$verified" >/dev/null
}
set_password() {
  if login "$1" "$2" 2>/dev/null; then return; fi
  echo "ALTER ROLE $1 PASSWORD '$2'" | psql -X -w -q -v ON_ERROR_STOP=1 "$owner"
  # Neon can go on checking against the old password for a moment.
  for pause in 0 2 4 8 16; do
    sleep "$pause"
    if login "$1" "$2" 2>/dev/null; then return; fi
  done
  login "$1" "$2"
}
set_password kratos "$KRATOS_PASSWORD"
set_password keto "$KETO_PASSWORD"
"""

# Migrations run before the service in its own container, so one that fails stops the task.
SERVE = """\
set -eu
server=$(cat /database/server)
export DSN="postgres://{service}:$PASSWORD@$server/{service}?sslmode=verify-full"
printf %s "$SETTINGS" > /tmp/settings.json
printf %s "$HELD" > /tmp/held
{service} migrate {migrate} --yes -c /tmp/settings.json
exec {service} serve -c /tmp/settings.json
"""

# A load balancer costs more than all the rest, and ECS registers only one port of a task
# without one. The gateway names the door in a header that a caller cannot set.
DOORS = {"kratos-public": 4433, "kratos-admin": 4434, "keto-read": 4466, "keto-write": 4467}
DOOR_HEADER = "x-nora-door"
ROUTER = """\
events {{}}
http {{
  access_log off;
  client_max_body_size 10m;
  map $http_{header} $door {{ {doors} }}
  map $request_uri $inside {{ "~^/[^/?]+(?<rest>/.*)$" $rest; }}
  server {{
    listen 8080;
    location / {{ proxy_pass http://$door$inside; }}
  }}
}}
""".format(header=DOOR_HEADER.replace("-", "_"),
           doors=" ".join(f"{door} 127.0.0.1:{port};" for door, port in DOORS.items()))

# Public subnets alone, because CDK pays for a NAT gateway in each zone to serve private ones.
network = ec2.Vpc(
    stack, "Network", max_azs=2,
    subnet_configuration=[
        ec2.SubnetConfiguration(name="Public", subnet_type=ec2.SubnetType.PUBLIC)])

# psql prints an address it cannot read, password and all, so none but a well-formed one gets in.
TEXT = r"(?:[A-Za-z0-9._~!$&'()*+,;=-]|%(?!00)[0-9A-Fa-f]{2})+"
ADDRESS = (rf"postgres(?:ql)?://{TEXT}:{TEXT}@[A-Za-z0-9.-]+(?::[0-9]{{1,5}})?/{TEXT}"
           r"(?:\?[A-Za-z0-9._~%&=+-]*)?")
address = CfnParameter(
    stack, "DatabaseAddress", no_echo=True, allowed_pattern=ADDRESS,
    description="The PostgreSQL address, with its password. On Neon, the direct one, not pooled.",
    constraint_description="must be a whole address, postgresql://ROLE:PASSWORD@HOST/DATABASE, "
    "with nothing around it. In the password, write %40 for @, %2F for /, %3F for ?, %3A for :, "
    "%23 for # and %25 for %.")


def generated(name: str) -> secrets.Secret:
    """A value AWS makes: 32 letters and digits, as Ory's settings and an address allow."""
    return secrets.Secret(stack, name, generate_secret_string=secrets.SecretStringGenerator(
        password_length=32, exclude_punctuation=True))


database_address = secrets.Secret(
    stack, "DatabaseAddressSecret", secret_string_value=SecretValue.cfn_parameter(address))
kratos_password = generated("KratosPassword")
keto_password = generated("KetoPassword")
kratos_secret = generated("KratosSecret")

task = ecs.FargateTaskDefinition(
    stack, "SignInTask", cpu=256, memory_limit_mib=512,
    runtime_platform=ecs.RuntimePlatform(cpu_architecture=ecs.CpuArchitecture.ARM64),
    volumes=[ecs.Volume(name="database")])
# It stays when the stack is deleted, because it says why a first deploy failed and was undone.
log = ecs.LogDrivers.aws_logs(stream_prefix="sign-in", log_group=logs.LogGroup(
    stack, "SignInLog", retention=logs.RetentionDays.ONE_MONTH,
    removal_policy=RemovalPolicy.RETAIN))


def container(
    name: str, image: str, script: str, *, environment: dict[str, str] | None = None,
    needs: dict[str, secrets.Secret] | None = None, **settings,
) -> ecs.ContainerDefinition:
    """One container of the task, run by its own shell, without the script's indents and comments."""
    lines = (line.strip() for line in script.splitlines())
    script = "\n".join(line for line in lines if line and not line.startswith("#"))
    return task.add_container(
        name, image=ecs.ContainerImage.from_registry(image), logging=log,
        entry_point=["/bin/sh", "-c"], command=[script], environment=environment,
        secrets={k: ecs.Secret.from_secrets_manager(v) for k, v in (needs or {}).items()},
        **settings)


prepare = container("prepare", POSTGRES, PREPARE, essential=False, needs={
    "ADDRESS": database_address, "KRATOS_PASSWORD": kratos_password,
    "KETO_PASSWORD": keto_password})
prepare.add_mount_points(
    ecs.MountPoint(source_volume="database", container_path="/database", read_only=False))


def ory(service: str, migrate: str, settings: dict, held: str, needs: dict, port: int) -> None:
    """Migrate, then serve, once the first step has ended well."""
    made = container(
        service, ory_image(service), SERVE.format(service=service, migrate=migrate),
        environment={"SETTINGS": stack.to_json_string(settings), "HELD": short(held)}, needs=needs,
        # Alive, never ready: the ready check asks the database and would keep it awake.
        health_check=ecs.HealthCheck(
            command=["CMD", "wget", "-q", "-O", "/dev/null",
                     f"http://127.0.0.1:{port}/health/alive"],
            start_period=Duration.seconds(300)))
    made.add_mount_points(
        ecs.MountPoint(source_volume="database", container_path="/database", read_only=True))
    made.add_container_dependencies(ecs.ContainerDependency(
        container=prepare, condition=ecs.ContainerDependencyCondition.SUCCESS))


ory("kratos", "sql -e", kratos_settings, "kratos/identity.schema.json",
    {"PASSWORD": kratos_password, "SECRETS_DEFAULT": kratos_secret}, DOORS["kratos-admin"])
ory("keto", "up", keto_settings, "keto/namespaces.ts", {"PASSWORD": keto_password},
    DOORS["keto-read"])
router = container(
    "router", NGINX, 'printf %s "$SETTINGS" > /tmp/nginx.conf\n'
    "exec nginx -c /tmp/nginx.conf -g 'daemon off;'", environment={"SETTINGS": ROUTER})
router.add_port_mappings(ecs.PortMapping(container_port=8080))

cluster = ecs.Cluster(stack, "Cluster", vpc=network)
cluster.add_default_cloud_map_namespace(name="nora.internal")
task_doors = ec2.SecurityGroup(stack, "SignInTaskGroup", vpc=network)
link_doors = ec2.SecurityGroup(stack, "GatewayLinkGroup", vpc=network)
task_doors.add_ingress_rule(link_doors, ec2.Port.tcp(8080))
sign_in = ecs.FargateService(
    stack, "SignIn", cluster=cluster, task_definition=task, assign_public_ip=True,
    security_groups=[task_doors], min_healthy_percent=100,
    # Without it, a stack whose first step fails is retried for hours before it says so.
    circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
    cloud_map_options=ecs.CloudMapOptions(
        container=router, container_port=8080, dns_record_type=discovery.DnsRecordType.SRV))

# For a test the task runs on capacity that AWS has to spare and may take back. All else is the same.
mode = CfnParameter(
    stack, "Mode", default="live", allowed_values=["live", "test"],
    description="test runs the sign-in service on Fargate Spot. It stays as the stack was made.")
CfnCondition(stack, "Test", expression=Fn.condition_equals(mode, "test"))
for made, setting, in_test, in_live in (
    (cluster, "CapacityProviders", ["FARGATE_SPOT"], Fn.ref("AWS::NoValue")),
    (sign_in, "CapacityProviderStrategy", [{"CapacityProvider": "FARGATE_SPOT", "Weight": 1}],
     Fn.ref("AWS::NoValue")),
    (sign_in, "LaunchType", Fn.ref("AWS::NoValue"), "FARGATE"),  # AWS refuses it beside the other
):
    made.node.default_child.add_property_override(
        setting, {"Fn::If": ["Test", in_test, in_live]})

api = gateway.HttpApi(
    stack, "SignInApi", default_authorizer=authorizers.HttpIamAuthorizer())
link = gateway.VpcLink(
    stack, "GatewayLink", vpc=network, security_groups=[link_doors],
    subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC))
for door in DOORS:
    api.add_routes(
        path=f"/{door}/{{proxy+}}", methods=[gateway.HttpMethod.ANY],
        integration=integrations.HttpServiceDiscoveryIntegration(
            door, sign_in.cloud_map_service, vpc_link=link,
            parameter_mapping=gateway.ParameterMapping().overwrite_header(
                DOOR_HEADER, gateway.MappingValue.custom(door))))


# What Nora sends to the doors that change nobody's rights. Each method is named, because a `*`
# in front of a door also matches the path of another door.
ORDINARY = {"kratos-public": ("GET", "POST", "DELETE"), "keto-read": ("GET", "POST")}


def making(*calls: str) -> iam.PolicyStatement:
    """The right to make these calls, each a method and a path, and no other."""
    return iam.PolicyStatement(
        actions=["execute-api:Invoke"],
        resources=[stack.format_arn(
            service="execute-api", resource=api.api_id, resource_name=f"$default/{call}")
            for call in calls])


def callers(name: str, *calls: str) -> iam.ManagedPolicy:
    return iam.ManagedPolicy(stack, name, statements=[making(*calls)])


CfnOutput(stack, "SignInToml", value=f"""\
[identity.managed]
region = "{stack.region}"
kratos_admin_url = "{api.api_endpoint}/kratos-admin"
kratos_public_url = "{api.api_endpoint}/kratos-public"
keto_read_url = "{api.api_endpoint}/keto-read"
keto_write_url = "{api.api_endpoint}/keto-write"
""", description="What goes into config.toml, in [identity.managed], in place of these keys there.")
CfnOutput(stack, "SignInPolicy",
          value=callers("SignInCall", *(
              f"{method}/{door}/*" for door, methods in ORDINARY.items() for method in methods
          )).managed_policy_arn,
          description="Lets a role check sessions and rights.")
sign_in_admin = callers("SignInAdmin", "*")
CfnOutput(stack, "SignInAdminPolicy",
          value=sign_in_admin.managed_policy_arn,
          description="Lets a role also make and change people and rights.")

# --- What starts Nora's work: one queue, whose messages say only where recorded work waits.

LONGEST = 1800  # seconds: AWS lets no function run longer
queue = sqs.Queue(
    stack, "Queue", fifo=True,
    # Every run is paid for. A message whose run was cut off comes back once, when the longest run
    # would have ended, and then it is too old. The work is recorded, and the sweep finds it.
    visibility_timeout=Duration.seconds(LONGEST), retention_period=Duration.hours(1))


def may(actions: list[str], *resources: str, **conditions: dict) -> iam.PolicyStatement:
    return iam.PolicyStatement(actions=actions, resources=list(resources),
                               conditions=conditions or None)


send = may(["sqs:SendMessage"], queue.queue_arn)
schedules = iam.Role(
    stack, "SchedulesRole", assumed_by=iam.ServicePrincipal(
        "scheduler.amazonaws.com",
        conditions={"StringEquals": {"aws:SourceAccount": stack.account}}),
    inline_policies={"Send": iam.PolicyDocument(statements=[send])})
# Work that is due now goes on the queue; work due later gets a schedule that puts it there.
start_work = iam.ManagedPolicy(stack, "StartWork", statements=[
    send,
    may(["scheduler:CreateSchedule"], stack.format_arn(
        service="scheduler", resource="schedule", resource_name="default/*")),
    may(["iam:PassRole"], schedules.role_arn,
        StringEquals={"iam:PassedToService": "scheduler.amazonaws.com"})])
scheduler.CfnSchedule(
    stack, "Sweep", schedule_expression="rate(1 hour)",
    flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
    # The short way to name a queue cannot give the message an id, which this queue asks for.
    target=scheduler.CfnSchedule.TargetProperty(
        arn=f"arn:{stack.partition}:scheduler:::aws-sdk:sqs:sendMessage",
        role_arn=schedules.role_arn, input=stack.to_json_string({
            "QueueUrl": queue.queue_url, "MessageBody": '{"kind":"sweep"}',
            "MessageGroupId": "sweep",
            "MessageDeduplicationId": "<aws.scheduler.execution-id>"})))

# --- Nora's own image, as functions outside the network.

image = CfnParameter(
    stack, "ImageUri",
    description="Nora's image for functions, in this account's own registry and this Region.")
nora_files = CfnParameter(
    stack, "NoraFiles", allowed_pattern="arn:.+:secretsmanager:.+",
    description="The ARN of the secret that holds Nora's four files.")
files_version = CfnParameter(
    stack, "FilesVersion", allowed_pattern=".{32,64}",
    description="The VersionId that AWS printed when that secret was last written.")
function_log = logs.LogGroup(
    stack, "FunctionLog", retention=logs.RetentionDays.ONE_MONTH,
    removal_policy=RemovalPolicy.RETAIN)
spans = logs.LogGroup(
    stack, "Spans", retention=logs.RetentionDays.ONE_MONTH, removal_policy=RemovalPolicy.DESTROY)
run_nora = iam.ManagedPolicy(stack, "RunNora", statements=[
    may(["secretsmanager:GetSecretValue"], nora_files.value_as_string, database_address.secret_arn),
    # X-Ray writes a function's spans into their log group with the function's own rights.
    may(["xray:PutTraceSegments"], "*"),
    may(["logs:CreateLogStream", "logs:PutLogEvents"], function_log.log_group_arn,
        spans.log_group_arn, stack.format_arn(
            service="logs", resource="log-group", resource_name=spans.log_group_name,
            arn_format=ArnFormat.COLON_RESOURCE_NAME))])


def function(
    name: str, *command: str, seconds: int, memory: int = 1769,
    rights: tuple[iam.IManagedPolicy, ...] = (), environment: dict[str, str] | None = None,
    **settings,
) -> functions.CfnFunction:
    """One command of Nora's image, with a role of its own: her files, the database, its log and
    `rights`."""
    role = iam.Role(
        stack, f"{name}Role", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        managed_policies=[run_nora, *rights])
    return functions.CfnFunction(
        stack, name, package_type="Image", architectures=["arm64"], role=role.role_arn,
        code=functions.CfnFunction.CodeProperty(image_uri=image.value_as_string),
        image_config=functions.CfnFunction.ImageConfigProperty(command=list(command)),
        memory_size=memory, timeout=seconds,
        logging_config=functions.CfnFunction.LoggingConfigProperty(
            log_group=function_log.log_group_name),
        environment=functions.CfnFunction.EnvironmentProperty(variables={
            "FILES_SECRET": nora_files.value_as_string,
            "FILES_VERSION": files_version.value_as_string,
            "DATABASE_SECRET": database_address.secret_arn,
            "BUCKET": files.bucket_name, "SIGN_IN": api.api_endpoint,
            "QUEUE": queue.queue_arn, "SCHEDULE_ROLE": schedules.role_arn,
            "SPANS": spans.log_group_name,
            **(environment or {})}), **settings)


def started(
    name: str, *command: str, environment: dict[str, str], **settings,
) -> tuple[functions.CfnFunction, functions.CfnVersion]:
    """A function whose runs begin from a snapshot of it already started, and the version that has
    it. A version never changes, so its description names what the template makes it of: when that
    changes, CloudFormation makes a new version, leads the calls there and deletes the old one."""
    made = function(
        name, *command, **settings, environment=environment,
        snap_start=functions.CfnFunction.SnapStartProperty(apply_on="PublishedVersions"))
    made.add_resource_dependency(schema)
    written = json.dumps(stack.resolve([
        list(command), made.memory_size, made.timeout, made.role, made.logging_config,
        made.environment]), sort_keys=True)
    return made, functions.CfnVersion(
        stack, f"{name}Version", function_name=made.ref, description=" ".join((
            hashlib.sha256(written.encode()).hexdigest()[:8], files_version.value_as_string,
            image.value_as_string)))


# CloudFormation calls it for each new image, and when the files or the database's address change,
# and shows its answer, before the others change.
# It runs before the web app has an address, and opens no door that would need the right one.
migrate = function("Migrate", "migrate", seconds=600, environment={"PORTAL": "https://localhost"})
schema = CfnCustomResource(
    stack, "Schema", service_token=migrate.attr_arn, service_timeout=660)
schema.add_property_override("Image", image.value_as_string)
schema.add_property_override("Files", files_version.value_as_string)


def open_to_all(
    name: str, version: functions.CfnVersion, **settings: str,
) -> functions.CfnUrl:
    """An address on the internet for a function that decides by itself whom it answers."""
    # An address leads to a name, never to a version itself.
    now = functions.CfnAlias(stack, f"{name}Now", name="now", function_name=version.function_name,
                             function_version=version.attr_version)
    address = functions.CfnUrl(stack, f"{name}Url", auth_type="NONE", qualifier=now.name,
                               target_function_arn=version.function_name, **settings)
    address.add_resource_dependency(now)  # AWS refuses one for a name that is not there yet
    # AWS asks both of a caller, and anybody may be one.
    functions.CfnPermission(
        stack, f"{name}Anybody", function_name=now.ref, principal="*",
        action="lambda:InvokeFunctionUrl", function_url_auth_type="NONE")
    functions.CfnPermission(
        stack, f"{name}ByUrl", function_name=now.ref, principal="*",
        action="lambda:InvokeFunction", invoked_via_function_url=True)
    return address


# CloudFront's address leads to this function, so the template cannot tell it that one. It reads it
# from here, by a name known before either is made. AWS takes no name that begins with `aws`.
told = "web-app-${AWS::StackName}"
read_address = iam.ManagedPolicy(stack, "ReadAddress", statements=[may(
    ["ssm:GetParameter"],
    Fn.sub("arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/" + told))])
# No runs are reserved for it: AWS refuses that on a new account, whose limit is 10 in all.
_, door_version = started(
    "PublicDoor", "nora.app.public_door_process", seconds=(longest_call := 60),
    rights=(door_files, sign_in_admin, start_work, read_address),
    # A whole answer may be 6 MB; one that is streamed, 200 MB. It is ready with the pages, and so is
    # its snapshot: her code is loaded then, and the first call that needs her starts her.
    environment={"PORTAL_NAME": Fn.sub(told),
                 # A domain it is told, so that no copy started during an update reads the old address.
                 "PORTAL": with_domain(f"https://{domain.value_as_string}").to_string(),
                 "AWS_LWA_INVOKE_MODE": "response_stream",
                 "AWS_LWA_READINESS_CHECK_PATH": "/"})
# This address stays open too, because CloudFront can sign a call with a body only when the browser
# sends the body's hash. Whoever calls it gets no more there than through CloudFront.
door_url = open_to_all("PublicDoor", door_version, invoke_mode="RESPONSE_STREAM")


def behaviour(cache: cloudfront.ICachePolicy, **settings: str | list[str]) -> dict:
    """How CloudFront treats some calls, by policies that AWS itself keeps."""
    return {"targetOriginId": "door", "viewerProtocolPolicy": "redirect-to-https",
            "cachePolicyId": cache.cache_policy_id, **settings}


# What may be kept is the web app's files that Caddy lets a browser keep, as its settings name them.
# Of who asks for one, CloudFront sends nothing on: no cookie, no query, no sign-in. All else, a new
# path too, goes to the function whole and is never kept.
[may_be_kept] = re.findall(r"@hashed \{\s+path (.+)", (ORY.parent / "portal/Caddyfile").read_text())
web_app = cloudfront.CfnDistribution(stack, "WebApp", distribution_config={
    "enabled": True, "httpVersion": "http2and3", "ipv6Enabled": True,
    "origins": [{
        "id": "door", "domainName": Fn.select(2, Fn.split("/", door_url.attr_function_url)),
        "customOriginConfig": {
            "originProtocolPolicy": "https-only", "originSslProtocols": ["TLSv1.2"],
            "originReadTimeout": longest_call},  # by itself it gives up after 30 seconds
        # By itself it asks up to twice more, and one call that hangs would run three times.
        "connectionAttempts": 1}],
    "cacheBehaviors": [
        {"pathPattern": path, **behaviour(cloudfront.CachePolicy.CACHING_OPTIMIZED)}
        for path in may_be_kept.split()],
    "defaultCacheBehavior": behaviour(
        cloudfront.CachePolicy.CACHING_DISABLED,
        # Not the host, by which AWS finds the function.
        originRequestPolicyId=(cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER
                               .origin_request_policy_id),
        allowedMethods=["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "POST", "DELETE"])})
web_app.add_property_override("DistributionConfig.Aliases", with_domain([domain.value_as_string]))
web_app.add_property_override("DistributionConfig.ViewerCertificate", with_domain({
    "AcmCertificateArn": certificate.value_as_string, "SslSupportMethod": "sni-only",
    "MinimumProtocolVersion": "TLSv1.2_2021"}))
ssm.CfnParameter(stack, "WebAppAddress", name=Fn.sub(told), type="String", value=portal)
CfnOutput(stack, "PublicDoorAddress", value=portal, description="Where the web app opens.")
CfnOutput(stack, "CloudFrontHost", value=cloudfront_host,
          description="Where the DNS record of a domain of your own points.")

# The one she answers with, and the one she reflects with. Bedrock asks for all three: the profile,
# the model here, and the model wherever it then runs.
MODELS = ("amazon.nova-2-lite-v1:0", "amazon.ergo-1.0")
profiles = [stack.format_arn(
    service="bedrock", resource="inference-profile", resource_name=f"global.{name}")
    for name in MODELS]
ask = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
model = iam.ManagedPolicy(stack, "Model", statements=[
    may(ask, *profiles),
    may(ask, *(stack.format_arn(service="bedrock", region=region, account="",
                                resource="foundation-model", resource_name=name)
               for name in MODELS for region in (stack.region, "")),
        StringEquals={"bedrock:InferenceProfileArn": profiles})])
# The computer her commands and files run on, for minutes at a time. It has no role, and a network of
# its own with no way out: a program there, whoever wrote it, reaches nothing of anybody's. Not every
# Region has it, so nothing of it is made until somebody wants one.
computer_zone = CfnParameter(
    stack, "ComputerZone", default="", allowed_pattern=r"([a-z]+\d-az\d)?",
    description="The ID of a zone that has Code Interpreter, for her computer; empty for none.")
wanted = CfnCondition(stack, "HasComputer", expression=Fn.condition_not(
    Fn.condition_equals(computer_zone, "")))
nowhere = ec2.CfnVPC(
    stack, "Nowhere", cidr_block="10.1.0.0/24", enable_dns_support=False,
    # deploy.py finds it by this name.
    tags=[CfnTag(key="Name", value=Fn.sub("${AWS::StackName} computer"))])
walls = ec2.CfnSecurityGroup(
    stack, "Walls", group_description="Nothing in or out", vpc_id=nowhere.ref,
    # Without a rule AWS adds one that allows everything out.
    security_group_egress=[ec2.CfnSecurityGroup.EgressProperty(
        ip_protocol="icmp", cidr_ip="255.255.255.255/32", from_port=252, to_port=86)])
room = ec2.CfnSubnet(stack, "Room", vpc_id=nowhere.ref, cidr_block="10.1.0.0/24",
                     availability_zone_id=computer_zone.value_as_string)
# Its `Ref` is its ID, though AWS's documentation says the ARN.
computer = agentcore.CfnCodeInterpreterCustom(
    # A name is taken once in an account and may have no hyphen, unlike the stack's.
    stack, "Computer", name=Fn.join("_", Fn.split("-", Fn.ref("AWS::StackName"))),
    network_configuration={"networkMode": "VPC", "vpcConfig": {
        "securityGroups": [walls.ref], "subnets": [room.ref]}})
use_computer = iam.ManagedPolicy(stack, "UseComputer", statements=[may(
    [f"bedrock-agentcore:{call}" for call in (
        "StartCodeInterpreterSession", "InvokeCodeInterpreter", "StopCodeInterpreterSession")],
    computer.attr_code_interpreter_arn)])
for made in (nowhere, walls, room, computer, use_computer.node.default_child):
    made.cfn_options.condition = wanted
# AWS holds a computer's address in its network for hours after the computer is gone, and a stack that
# had to delete the network would fail on it. So it stays, empty, until deploy.py can delete it.
for made in (nowhere, walls, room):
    made.apply_removal_policy(RemovalPolicy.RETAIN)
use_computer_if_any = iam.ManagedPolicy.from_managed_policy_arn(
    stack, "UseComputerIfAny", Fn.condition_if(
        wanted.logical_id, use_computer.managed_policy_arn, Aws.NO_VALUE).to_string())
take_work = iam.ManagedPolicy(stack, "TakeWork", statements=[may(
    ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], queue.queue_arn)])
work, work_version = started(
    "Work", "nora", "work-door", "--port", "8080", seconds=LONGEST,
    rights=(write, sign_in_admin, start_work, take_work, model, use_computer_if_any),
    # Her 503 uses the message up all the same. Kept, it would hold back its room's next messages
    # for half an hour.
    environment={"PORTAL": portal, "AWS_LWA_PASS_THROUGH_PATH": "/work",
                 "COMPUTER": Fn.condition_if(
                     wanted.logical_id, computer.attr_code_interpreter_arn, Aws.NO_VALUE).to_string()})
# To publish it is to start her, and she refuses to start while her sign-in service does not answer.
work_version.node.add_dependency(sign_in, api, task_doors)
Validations.of(work).acknowledge(Acknowledgment(
    id="CloudFormation-Validate::E3717",
    reason="AWS raised the limit from 900 seconds to 1800, and CDK's own rule is older."))
functions.CfnEventSourceMapping(
    stack, "WorkFromQueue", function_name=work_version.ref, event_source_arn=queue.queue_arn,
    batch_size=1,
    # It bounds how many runs use the database at once. It must stay far above what does run: near
    # its limit AWS takes a message and holds it, with its whole room, until a long run has ended.
    scaling_config=functions.CfnEventSourceMapping.ScalingConfigProperty(maximum_concurrency=20))

# Telegram calls it with each message. It loads what records one and nothing else of Nora, and
# nothing of a call is read before Telegram's secret is.
record = iam.ManagedPolicy(stack, "RecordMessage", statements=[
    # It reads what somebody may do.
    making("GET/keto-read/*", "POST/keto-read/*"),
    send])
_, events = started(
    "Events", "nora.app.telegram_receiver", seconds=60, memory=512, rights=(record,),
    environment={"PORTAL": portal, "AWS_LWA_PORT": "9113"})
CfnOutput(stack, "TelegramAddress",
          value=open_to_all("Events", events).attr_function_url + "telegram",
          description="What to give Telegram, with the secret.")
CfnOutput(stack, "WorkQueue", value=queue.queue_url,
          description="Where a message starts recorded work.")

# --- One page of numbers that AWS keeps anyway.


def widget(title: str, stat: str, *metrics: list) -> dict:
    # A dot is what the line before says there, as AWS reads it, too.
    metrics = [["." if part == before else part for part, before in zip(line, last, strict=True)]
               for line, last in zip(metrics, ([None] * 4, *metrics), strict=False)]
    return {"type": "metric", "width": 12, "properties": {
        "title": title, "stat": stat, "region": "${AWS::Region}", "metrics": metrics}}


def of_each_function(title: str, stat: str, metric: str) -> dict:
    return widget(title, stat, *(["AWS/Lambda", metric, "FunctionName", f"${{{name}}}"]
                                 for name in ("PublicDoor", "Events", "Work")))


cloudwatch.CfnDashboard(stack, "Numbers", dashboard_body=Fn.sub(json.dumps({"widgets": [
    of_each_function("Calls", "Sum", "Invocations"),
    of_each_function("Errors", "Sum", "Errors"),
    of_each_function("Duration", "Average", "Duration"),
    widget("Oldest message in the queue", "Maximum",
           ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", "${Name}"]),
    widget("Tokens: in, read back, kept, out", "Sum", *(
        ["AWS/Bedrock", f"{tokens}TokenCount", "ModelId", f"global.{name}"]
        for name in MODELS for tokens in ("Input", "CacheReadInput", "CacheWriteInput", "Output"))),
]}, separators=(",", ":")), {"Name": queue.queue_name}))

app.synth()
