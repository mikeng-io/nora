"""The written template's own task and functions, run here against a PostgreSQL with TLS. It needs
Docker: `uv run pytest test_run.py`. CI does not run it."""

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from base64 import b64encode
from gzip import decompress as gunzip
from pathlib import Path

import pytest

# The server of the release, with the extension Nora's schema needs.
SERVER = (Path(__file__).resolve().parents[1] / "postgres/image").read_text().strip()
AUTHORITIES = "/etc/ssl/certs/ca-certificates.crt"
OWNER = "postgresql://nora_owner:made-up-owner@{host}:5432/nora?sslmode=require&channel_binding=require"
SECRETS = {"KratosPassword": "k" * 16 + "Kp3" * 5, "KetoPassword": "t" * 16 + "Tp4" * 5,
           "KratosSecret": "s" * 16 + "Sd5" * 5}


def docker(*args: str, check: bool = True, timeout: int = 180, **more) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, **more)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout + done.stderr


def _filled(value: str | dict) -> str:
    """A setting of the task as the stack hands it over: all that it fills in is the web app's host."""
    parts = [value] if isinstance(value, str) else value["Fn::Join"][1]
    return "".join(p if isinstance(p, str) else PORTAL.partition("://")[2] for p in parts)


class Task:
    """One start of the task: its containers share a network and a volume, as on Fargate."""

    def __init__(self, containers: dict, network: str, authority, host: str = "db.test"):
        self.name, self.containers = f"nora-aws-{uuid.uuid4().hex[:8]}", containers
        self.authority, self.host = authority, host
        docker("volume", "create", self.name)
        self.start("router", "--network", network, "-p", "127.0.0.1::8080")
        self.port = docker("port", f"{self.name}-router", "8080").split(":")[-1].strip()

    def start(self, which: str, *options: str) -> None:
        made, name = self.containers[which], f"{self.name}-{which}"
        env = {e["Name"]: _filled(e["Value"]) for e in made.get("Environment", [])}
        for secret in made.get("Secrets", []):
            held = re.sub(r"[0-9A-F]{8}$", "", secret["ValueFrom"]["Ref"])
            env[secret["Name"]] = SECRETS.get(held) or OWNER.format(host=self.host)
        docker("create", "--name", name, "--memory", "512m", "--entrypoint", made["EntryPoint"][0],
               *(options or ("--network", f"container:{self.name}-router")),
               *(x for m in made.get("MountPoints", []) for x in (
                   "-v", f"{self.name}:{m['ContainerPath']}{':ro' if m['ReadOnly'] else ''}")),
               *(x for k, v in env.items() for x in ("-e", f"{k}={v}")),
               made["Image"], *made["EntryPoint"][1:], *made["Command"])
        if self.authority:
            docker("cp", str(self.authority), f"{name}:{AUTHORITIES}")
        docker("start", name)

    def ended(self, which: str) -> int:
        return int(docker("wait", f"{self.name}-{which}"))

    def log(self, which: str) -> str:
        return docker("logs", f"{self.name}-{which}")

    def serve(self) -> None:
        """Start as ECS does: the first step to its good end, then both services to alive."""
        self.start("prepare")
        assert self.ended("prepare") == 0, self.log("prepare")
        for service in ("kratos", "keto"):
            self.start(service)
        for service in ("kratos", "keto"):
            self.wait_alive(service)

    def wait_alive(self, service: str) -> None:
        check = self.containers[service]["HealthCheck"]["Command"][1:]
        until = time.monotonic() + 150
        while subprocess.run(["docker", "exec", f"{self.name}-{service}", *check],
                             capture_output=True).returncode:
            running = docker("inspect", "-f", "{{.State.Running}}", f"{self.name}-{service}")
            assert "true" in running and time.monotonic() < until, self.log(service)[-3000:]
            time.sleep(1)

    def call(self, method: str, path: str, body=None, door: str | None = None):
        """A call as the gateway passes it on: the path whole, the door it chose in the header."""
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json",
                     "x-nora-door": door or path.split("/")[1]})
        try:
            with urllib.request.build_opener(_Stay).open(request, timeout=30) as answer:
                text = answer.read()
                return answer.status, json.loads(text) if text else None
        except urllib.error.HTTPError as answer:
            return answer.code, None

    def remove(self) -> None:
        for which in self.containers:
            docker("rm", "-f", f"{self.name}-{which}", check=False)
        docker("volume", "rm", "-f", self.name, check=False)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def _openssl(there, command: str) -> None:
    subprocess.run(["openssl", *command.split()], cwd=there, check=True, capture_output=True)


def _signed(there, file: str, host: str) -> None:
    """A key and a certificate for `host`, signed by the authority in `there`."""
    (there / "name.cnf").write_text(f"subjectAltName=DNS:{host}\n")
    _openssl(there, f"req -newkey rsa:2048 -nodes -subj /CN=made-up -keyout {file}.key "
                    f"-out {file}.csr")
    _openssl(there, f"x509 -req -in {file}.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 "
                    f"-extfile name.cnf -out {file}.pem")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    """PostgreSQL for `db.test`, signed by an authority of its own, with an owner like Neon's:
    no superuser, but one who may make roles and databases."""
    there, name = tmp_path_factory.mktemp("tls"), f"nora-aws-db-{uuid.uuid4().hex[:8]}"
    _openssl(there, "req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=made-up-authority "
             "-keyout ca.key -out ca.pem")
    _signed(there, "server", "db.test")
    docker("network", "create", name)
    docker("create", "--name", name, "--network", name, "--network-alias", "db.test",
           "--network-alias", "other.test", "-e", "POSTGRES_PASSWORD=made-up-superuser",
           "--entrypoint", "/bin/sh", SERVER, "-c",
           "chown postgres /server.key && chmod 600 /server.key && exec docker-entrypoint.sh "
           "postgres -c ssl=on -c ssl_cert_file=/server.pem -c ssl_key_file=/server.key")
    for file in ("server.key", "server.pem"):
        docker("cp", str(there / file), f"{name}:/{file}")
    docker("start", name)

    def sql(text: str, of: str = "postgres") -> str:
        return docker("exec", "-i", name, "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
                      "-h", "127.0.0.1", "-U", "postgres", of, input=text).strip()

    until = time.monotonic() + 90
    while "accepting" not in docker("exec", name, "pg_isready", "-h", "127.0.0.1", check=False):
        assert time.monotonic() < until, docker("logs", name)
        time.sleep(1)
    sql("CREATE ROLE nora_owner LOGIN CREATEDB CREATEROLE PASSWORD 'made-up-owner';\n"
        "CREATE ROLE nora_reader LOGIN;\n"
        "CREATE DATABASE nora OWNER nora_owner;")
    sql("CREATE EXTENSION vector", of="nora")  # Neon lets its owner do this; a plain server does not
    yield {"network": name, "authority": there / "ca.pem", "sql": sql}
    docker("rm", "-f", "-v", name)
    docker("network", "rm", name)


@pytest.fixture
def start(containers, database):
    """Make a task; every one made is removed at the end."""
    made = []

    def _start(**how) -> Task:
        made.append(Task(containers, database["network"],
                         **{"authority": database["authority"], **how}))
        return made[-1]

    yield _start
    for task in made:
        task.remove()


def _who_gets_in(database) -> set[str]:
    """The roles that may open Nora's own database. From inside, the server asks no password."""
    inside = set()
    for role in ("kratos", "keto", "nora_owner", "nora_reader"):
        said = docker("exec", database["network"], "psql", "-X", "-h", "127.0.0.1", "-U", role,
                      "-At", "-c", "SELECT 'inside'", "nora", check=False)
        assert ("inside" in said) != ("permission denied for database" in said), said
        inside |= {role} if "inside" in said else set()
    return inside


def _everything(database) -> str:
    dump = docker("exec", database["network"], "pg_dumpall", "-h", "127.0.0.1", "-U", "postgres")
    return re.sub(r"(?m)^\\(un)?restrict .*$", "", dump)


def test_both_services_come_up_and_a_second_start_changes_nothing(start, database):
    task = start()
    task.serve()
    status, person = task.call("POST", "/kratos-admin/admin/identities", {
        "schema_id": "nora_identity", "traits": {"display_name": "Made Up", "social": True}})
    assert status == 201
    read = task.call("GET", f"/kratos-admin/admin/identities/{person['id']}")
    assert read[0] == 200 and read[1]["traits"] == person["traits"]
    assert task.call("GET", "/kratos-public/sessions/whoami")[0] == 401

    right = {"namespace": "Workspace", "object": "home", "relation": "grant_speak",
             "subject_set": {"namespace": "Identity", "object": person["id"], "relation": ""}}
    assert task.call("PATCH", "/keto-write/admin/relation-tuples",
                     [{"action": "insert", "relation_tuple": right}])[0] == 204
    ask = [{**right, "relation": "speak"}, {**right, "relation": "view"}]
    status, answer = task.call(
        "POST", "/keto-read/relation-tuples/batch/check", {"tuples": ask})
    assert status == 200 and [r["allowed"] for r in answer["results"]] == [True, False]

    assert _who_gets_in(database) == {"nora_owner", "nora_reader"}
    before = _everything(database)
    assert person["id"] in before
    again = start()
    again.serve()
    assert _everything(database) == before
    assert _who_gets_in(database) == {"nora_owner", "nora_reader"}
    assert again.call("GET", f"/kratos-admin/admin/identities/{person['id']}")[0] == 200
    logged = "".join(again.log(which) + task.log(which) for which in task.containers)
    assert "Ory Kratos" in logged
    assert not [value for value in (*SECRETS.values(), "made-up-owner") if value in logged]


def test_a_start_lets_nobody_back_into_noras_database(start, database):
    start().serve()
    database["sql"]("REVOKE CONNECT ON DATABASE nora FROM nora_reader")
    try:
        start().serve()
        assert _who_gets_in(database) == {"nora_owner"}
    finally:
        database["sql"]("GRANT CONNECT ON DATABASE nora TO nora_reader")


def test_an_ordinary_door_never_opens_the_admin_or_write_side(start):
    task = start()
    task.serve()
    for door, inside in (("kratos-public", "/admin/identities"),
                         ("kratos-public", "/../kratos-admin/admin/identities"),
                         ("kratos-public", "/%2e%2e/kratos-admin/admin/identities")):
        assert task.call("GET", f"/{door}{inside}")[0] != 200
        assert task.call("GET", f"/kratos-admin{inside}", door=door)[0] != 200
    assert task.call("PATCH", "/keto-write/admin/relation-tuples", [], door="keto-read")[0] == 404
    assert task.call("GET", "/kratos-admin/admin/identities")[0] == 200  # the door it is on


def test_the_health_check_leaves_the_database_alone(start, database):
    task = start()
    task.serve()
    time.sleep(3)

    def used() -> str:
        return database["sql"]("SELECT max(query_start) FROM pg_stat_activity "
                               "WHERE datname IN ('kratos', 'keto')")

    before = used()
    for service in ("kratos", "keto"):
        task.wait_alive(service)
    assert used() == before
    docker("exec", f"{task.name}-kratos", "wget", "-q", "-O", "/dev/null",
           "http://127.0.0.1:4434/health/ready")
    assert used() != before  # the ready check does ask it


def test_the_first_step_fails_when_a_login_does_not_work(start, database):
    start().serve()
    database["sql"]("ALTER ROLE keto NOLOGIN")
    try:
        task = start()
        task.start("prepare")
        assert task.ended("prepare") != 0
        assert "not permitted to log in" in task.log("prepare")
        assert SECRETS["KetoPassword"] not in task.log("prepare")
    finally:
        database["sql"]("ALTER ROLE keto LOGIN")


def test_the_first_step_fails_when_the_role_cannot_close_its_database(start, database):
    database["sql"]("ALTER DATABASE nora OWNER TO postgres; "
                    "GRANT CONNECT ON DATABASE nora TO PUBLIC")
    try:
        task = start()
        task.start("prepare")
        assert task.ended("prepare") != 0
        assert "does not own the database" in task.log("prepare")
    finally:
        database["sql"]("ALTER DATABASE nora OWNER TO nora_owner")


@pytest.mark.parametrize("wrong", [{"authority": None}, {"host": "other.test"}],
                         ids=["unknown authority", "another name"])
def test_a_wrong_certificate_is_refused(start, wrong):
    task = start(**wrong)
    task.start("prepare")
    assert task.ended("prepare") != 0
    assert "certificate" in task.log("prepare")
    host = wrong.get("host", "db.test")
    for service in ("kratos", "keto"):
        docker("run", "--rm", "-v", f"{task.name}:/database", "--entrypoint", "/bin/sh",
               task.containers["prepare"]["Image"], "-c", f"echo {host}:5432 > /database/server")
        task.start(service)
        until = time.monotonic() + 60
        while "x509" not in task.log(service):
            assert time.monotonic() < until, task.log(service)[-3000:]
            time.sleep(1)


# --- The functions, through AWS's own emulator of Lambda.

HERE = Path(__file__).resolve().parent
RIE = "public.ecr.aws/lambda/provided@sha256:87fa2d8d5dd053118eca3762b14764beb05847461b56e7b8eb4670b2ea365f0f"
TELEGRAM = "api.telegram.org"
PORTAL = "https://madeup.cloudfront.net"
GATEWAY = "madeup.execute-api.ap-southeast-1.amazonaws.com"
MEDIA_KEY = b64encode(b"made-up media key, 32 bytes long").decode()

# Secrets Manager, the queue, the address where CloudFormation waits for an answer, a model that
# wants to say one thing, and Telegram, which tells what it was given to send.
AWS = """
import json, os, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Aws(BaseHTTPRequestHandler):
    told = asked = traced = b""
    queue = []
    def do_POST(self):
        sent = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/traces":  # its two headers, then the spans
            Aws.traced += b"%s %s " % tuple(
                self.headers["x-aws-log-" + each].encode() for each in ("group", "stream")) + sent
            return self.say(b"")
        asked = json.loads(sent)
        if self.headers.get("X-Amz-Target") == "AmazonSQS.SendMessage":
            Aws.queue.append(asked)
            said = {"MessageId": "1"}
        elif self.path.startswith("/schedules/"):
            said = {"ScheduleArn": "made-up"}
        elif self.path.startswith("/bot7000000001:made-up/"):
            said = {"ok": True, "result": self.telegram(self.path.split("/")[2], asked)}
        elif self.path == "/v1/chat/completions":
            Aws.asked += json.dumps(asked).encode()
            return self.speak(asked)
        elif asked.get("SecretId") == "NoraFiles" and asked.get("VersionId") != "0" * 32:
            return self.send_error(400)  # a snapshot keeps what it read: the version must be named
        elif self.headers.get("X-Amz-Target") == "AmazonSSM.GetParameter":
            said = {"Parameter": {"Value": {"web-app-${AWS::StackName}": os.environ["OWN"]}[asked["Name"]]}}
        else:
            said = {"SecretString": json.loads(os.environ["HELD"])[asked["SecretId"]]}
        self.say(json.dumps(said).encode())
    def do_PUT(self):
        Aws.told = self.rfile.read(int(self.headers["Content-Length"])); self.say(b"")
    def do_GET(self):
        self.say({"/queue": json.dumps(Aws.queue).encode(),
                  "/asked": Aws.asked, "/traced": repr(Aws.traced).encode()}.get(self.path, Aws.told))
    def telegram(self, method, asked):
        me = {"id": 7000000001, "is_bot": True, "first_name": "Nora", "username": "made_up_bot"}
        if method == "getMe":
            return me
        if method != "sendMessage":
            return True
        Aws.told += asked["text"].encode()
        return {"message_id": 9, "date": int(time.time()), "text": asked["text"], "from": me,
                "chat": {"id": asked["chat_id"], "type": "supergroup"}}
    def speak(self, asked):
        may = "message_send" in [tool["function"]["name"] for tool in asked.get("tools") or ()]
        call = {"index": 0, "id": "one", "type": "function", "function": {
            "name": "message_send", "arguments": '{"text": "made-up answer"}'}}
        first, last = ({"tool_calls": [call]}, "tool_calls") if (
            may and asked["messages"][-1]["role"] != "tool") else ({"content": "done"}, "stop")
        self.say(b"".join(b"data: %s\\n\\n" % json.dumps({
            "id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m", "choices": [
                {"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": end}],
        }).encode() for delta, end in ((first, None), ({}, last))) + b"data: [DONE]\\n\\n")
    def say(self, body):
        self.send_response(200); self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/json")
        self.end_headers(); self.wfile.write(body)
ThreadingHTTPServer(("", 9000), Aws).serve_forever()
"""
# The gateway: the door it chose in the header, and the path whole.
PASS_ON = """events {} http { server_names_hash_bucket_size 128; server { listen 443 ssl; server_name GATEWAY; ssl_certificate /gateway.pem;
ssl_certificate_key /gateway.key; location ~ ^/([^/]+)/ { proxy_set_header x-nora-door $1;
proxy_pass http://ROUTER:8080$request_uri; } } resolver 127.0.0.11;
server { listen 443 ssl; server_name *.ap-southeast-1.amazonaws.com TELEGRAM; ssl_certificate /aws.pem;
ssl_certificate_key /aws.key; location / { proxy_pass http://NAME-aws:9000; }
location /FILES { return 200; } } }"""  # the bucket, which is there
SERVICES = [f"{name}.ap-southeast-1.amazonaws.com" for name in ("s3", "sqs", "scheduler", "xray")]
MADE = {"SignInApi": f"https://{GATEWAY}",  # what the stack fills in, once made
        "Queue": f"arn:aws:sqs:ap-southeast-1:{'0' * 12}:made-up.fifo",
        "SchedulesRole": f"arn:aws:iam::{'0' * 12}:role/made-up"}
# What AWS's library trusts, in place of the system's own.
AWS_TRUSTS = "/app/.venv/lib/python3.12/site-packages/certifi/cacert.pem"


@pytest.fixture(scope="session")
def image() -> str:
    """Nora's own image and the function's on top of it, as the guide builds them."""
    docker("build", "--network=host", "-t", "nora", str(HERE.parents[1]), timeout=900)
    docker("build", "--network=host", "-f", str(HERE.parent / "portal/Dockerfile"), "-t", "nora-portal",
           str(HERE.parents[1]), timeout=900)
    docker("build", "-t", "nora-function", str(HERE), timeout=600)
    return "nora-function"


@pytest.fixture(scope="session")
def emulator(tmp_path_factory) -> Path:
    there = tmp_path_factory.mktemp("emulator") / "rie"
    name = f"nora-aws-rie-{uuid.uuid4().hex[:8]}"
    docker("create", "--platform", "linux/arm64", "--name", name, RIE, "x")
    docker("cp", f"{name}:/usr/local/bin/aws-lambda-rie", str(there))
    docker("rm", name)
    return there


def _files(**changed: str) -> dict[str, str]:
    """An installer's four files: the examples, with what the guide says to change."""
    root = HERE.parents[1]
    return {
        "config.toml": (root / "config.example.toml").read_text(),
        "identity.toml": "", "policy.toml": 'default = "deny"\n[units.home]\n'
        'workspace = "default"\nprimary = true\n[[conversations]]\nplatform = "telegram"\n'
        'id = "1"\nunit = "home"\nlabel = "Home"\npersons = []\n',
        "secret.toml": f'[credentials]\nMEDIA_ENCRYPTION_KEY = "{MEDIA_KEY}"\n', **changed}


@pytest.fixture
def run(template, image, emulator, database):
    """Start one of the template's functions, on a disk it cannot write to, as nobody it knows."""
    made = []

    def _run(which: str, files: dict | None = None, address: str = "", router="", friend=""):
        network, there, name = (
            database["network"], database["authority"].parent, f"nora-aws-fn-{uuid.uuid4().hex[:8]}")
        made.extend((name, f"{name}-aws", f"{name}-gateway"))
        held = {"NoraFiles": json.dumps(files or _files()),
                "DatabaseAddressSecret": address or OWNER.format(host="db.test")}
        docker("run", "-d", "--name", f"{name}-aws", "--network", network, "--network-alias",
               f"{name}-aws", *(("--network-alias", friend) if friend else ()), "-e", f"HELD={json.dumps(held)}", "-e", f"OWN={PORTAL}", "--entrypoint",
               "/app/.venv/bin/python", image, "-c", AWS)
        if router:
            if not (there / "gateway.pem").exists():
                _signed(there, "gateway", GATEWAY)
                _signed(there, "aws", f"*.ap-southeast-1.amazonaws.com,DNS:{TELEGRAM}")
            docker("create", "--name", f"{name}-gateway", "--network", network,
                   *(x for host in (GATEWAY, TELEGRAM, *SERVICES)
                                      for x in ("--network-alias", host)), "nginx:stable-alpine", "nginx", "-c", "/pass.conf",
                   "-g", "daemon off;")
            (there / "pass.conf").write_text(PASS_ON.replace("ROUTER", router).replace("NAME", name)
                .replace("GATEWAY", GATEWAY).replace("TELEGRAM", TELEGRAM))
            for file in ("pass.conf", "gateway.pem", "gateway.key", "aws.pem", "aws.key"):
                docker("cp", str(there / file), f"{name}-gateway:/{file}")
            docker("start", f"{name}-gateway")
        [function] = [r["Properties"] for i, r in template["Resources"].items()
                      if r["Type"] == "AWS::Lambda::Function" and i == which]
        env = {key: value if isinstance(value, str) else
               value["Fn::Sub"] if "Fn::Sub" in value else PORTAL if "Fn::Join" in value else
               MADE[re.sub(r"[0-9A-F]{8}$", "", value["Fn::GetAtt"][0])]
               if "Fn::GetAtt" in value else re.sub(r"[0-9A-F]{8}$", "", value["Ref"])
               for key, value in function["Environment"]["Variables"].items()
               if "Fn::If" not in value}  # her computer, which nobody switched on here
        env |= {"FILES_VERSION": "0" * 32,
                "AWS_REGION": "ap-southeast-1", "AWS_DEFAULT_REGION": "ap-southeast-1",
                "AWS_ACCESS_KEY_ID": "made-up", "AWS_SECRET_ACCESS_KEY": "made-up-role-key",
                "AWS_ENDPOINT_URL_SECRETS_MANAGER": f"http://{name}-aws:9000",
                "AWS_ENDPOINT_URL_SSM": f"http://{name}-aws:9000",
                "AWS_LAMBDA_FUNCTION_TIMEOUT": str(function["Timeout"]),
                "AWS_LAMBDA_FUNCTION_MEMORY_SIZE": str(function["MemorySize"])}
        # Without a way to look up a name outside, nothing here can call AWS.
        docker("create", "--name", name, "--network", network, "-p", "127.0.0.1::8000",
               "--dns", "127.0.0.1", "-v", f"{database['authority']}:{AWS_TRUSTS}:ro",
               "--read-only", "--tmpfs", "/tmp:mode=1777", "--user", "993:990", "--cpus", "1",
               "--memory", f"{function['MemorySize']}m",
               "-v", f"{emulator}:/rie:ro", "-v", f"{database['authority']}:{AUTHORITIES}:ro",
               *(x for k, v in env.items() for x in ("-e", f"{k}={v}")),
               "--entrypoint", "/rie", image, "--runtime-interface-emulator-address",
               "0.0.0.0:8000", "/app/.venv/bin/python", "/opt/nora/start.py",
               *function["ImageConfig"]["Command"])
        docker("start", name)
        return Function(name)

    yield _run
    for name in made:
        docker("rm", "-f", "-v", name, check=False)


class CallFailedError(Exception):
    """The emulator's answer when the function did not start, and the function's log."""


def _call(method: str, path: str, body: str = "", **headers: str) -> dict:
    """An HTTP call as the function hears of it."""
    path, _, query = path.partition("?")
    return {"version": "2.0", "rawPath": path, "rawQueryString": query,
            "headers": {"host": "x", **headers}, "body": body, "isBase64Encoded": False,
            "requestContext": {"http": {"method": method, "path": path, "protocol": "HTTP/1.1",
                                        "sourceIp": "127.0.0.1", "userAgent": "test"},
                               "domainName": "x", "requestId": "1", "timeEpoch": 1}}


def _nudge(**body: str) -> dict:
    """A message as the queue hands it to the function."""
    return {"Records": [{"messageId": "1", "eventSource": "aws:sqs", "body": json.dumps(body)}]}


class Function:
    def __init__(self, name: str):
        self.name = name
        self.port = docker("port", name, "8000").split(":")[-1].strip()

    def invoke(self, event: dict) -> bytes:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/2015-03-31/functions/function/invocations",
            data=json.dumps(event).encode())
        try:
            with urllib.request.urlopen(request, timeout=100) as answer:
                return answer.read()
        except urllib.error.HTTPError as answer:
            raise CallFailedError(answer.read().decode() + self.log()) from None

    def get(self, path: str) -> tuple[int, bytes]:
        """A call as the function's address passes it on; the answer is its head, then its body."""
        said = self.invoke(_call("GET", path))
        head, _, body = said.partition(b"\0" * 8)
        return json.loads(head)["statusCode"], body

    def log(self) -> str:
        return docker("logs", self.name)

    def started(self) -> float:
        """The seconds that its start took, as the emulator counts them."""
        return float(re.search(r"INIT REPORT\(durationMs: ([\d.]+)", self.log())[1]) / 1000

    def told(self, what: str = "") -> str:
        return docker(
            "exec", f"{self.name}-aws", "/app/.venv/bin/python", "-c", "import urllib.request as u;"
            f"print(u.urlopen('http://127.0.0.1:9000/{what}').read().decode())").strip()

    def deploy(self, kind: str = "Create") -> dict:
        """What CloudFormation hears when it calls the function."""
        said = self.invoke({"RequestType": kind, "ResponseURL": f"http://{self.name}-aws:9000/answer",
                     "StackId": "stack", "RequestId": "one", "LogicalResourceId": "Schema"})
        told = self.told()
        assert told, (said, self.log())
        return json.loads(told)


def test_the_migration_answers_the_stack_and_the_door_opens(start, run, database, capsys):
    task = start()
    task.serve()
    step = run("Migrate")
    began = time.monotonic()
    assert step.deploy() == {"Status": "SUCCESS", "Reason": "", "PhysicalResourceId": "schema",
                             "StackId": "stack", "RequestId": "one", "LogicalResourceId": "Schema"}
    migrated = time.monotonic() - began
    assert step.deploy("Update")["Status"] == "SUCCESS"
    at = database["sql"]("SELECT version_num FROM alembic_version", of="nora")
    database["sql"]("UPDATE alembic_version SET version_num = 'from_a_newer_image'", of="nora")
    assert step.deploy("Update")["Status"] == "SUCCESS"  # as when an update is undone
    database["sql"](f"UPDATE alembic_version SET version_num = '{at}'", of="nora")
    door = run("PublicDoor", router=f"{task.name}-router")
    began = time.monotonic()
    assert door.get("/live") == (200, b'{"live": true}'), door.log()
    first = time.monotonic() - began
    began = time.monotonic()
    assert door.get("/ready") == (200, b'{"ready": true}'), door.log()
    second = time.monotonic() - began
    with capsys.disabled():
        print(f"\nmigration {migrated:.1f} s, first answer {first:.1f} s, next {second:.3f} s")


def test_the_function_serves_the_pages_as_home_does_and_nothing_beside_them(start, run):
    (task := start()).serve()
    assert run("Migrate").deploy()["Status"] == "SUCCESS"
    door = run("PublicDoor", router=f"{task.name}-router")
    def ask(path: str, method: str = "GET", body: str = "", **headers: str):
        head, _, said = door.invoke(_call(method, path, body, **headers)).partition(b"\0" * 8)
        head = json.loads(head)
        return head["statusCode"], {k.lower(): v for k, v in head["headers"].items()}, said

    settings = (HERE.parent / "portal/Caddyfile").read_text()
    block = settings.partition("(guarded) {\n\theader {\n")[2].partition("\n\t}")[0]
    guarded = {name.lower(): value for name, value in re.findall(r'(\S+) "?([^"\n]+)', block)}
    status, headers, page = ask("/")
    assert (status, page[:15].lower()) == (200, b"<!doctype html>"), door.log()
    assert len(guarded) == 7 and guarded.items() <= headers.items()
    # A platform's sign-in comes back to the second. Nobody else is asked, and it stays there.
    for address in ("/threads/made-up", "/self-service/methods/oidc/callback?code=a&state=b"):
        status, headers, said = ask(address)
        assert (status, said) == (200, page) and not {"via", "location"} & set(headers)
        assert guarded.items() <= headers.items()
    script = re.search(rb'src="(/assets/index-[^"]+\.js)"', page)[1].decode()
    _, headers, whole = ask(script)
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert guarded.items() <= {**headers, "cache-control": "no-store"}.items()
    _, headers, packed = ask(script, **{"accept-encoding": "gzip"})
    assert headers["content-encoding"] == "gzip" and gunzip(packed) == whole
    for missing in ("/assets/made-up.js", "/basemap/made-up.bin"):
        status, headers, said = ask(missing)
        assert (status, headers["cache-control"]) == (404, "no-store") and page not in said
    for up in ("/..", "/%2e%2e", "/..%2f..", "/assets/../..", "/assets/%2e%2e/%2e%2e", "/", ""):
        for file in ("/tmp/nora/secret.toml", "/opt/nora/start.py"):
            status, _, said = ask(up + file)
            assert (status, said) == (200, page) or status in (400, 404), up
    held = [docker("exec", door.name, "ls", "/tmp")]  # no page needed Nora, so she is not loaded
    # The door behind it knows the web app's address, and the sign-in service offers passkeys for it.
    # At the function's own, which stays open, nobody signs in.
    began = ("/v1/sign-in/passkey", "POST", "{}")
    status, _, said = ask(*began, origin=PORTAL)
    assert (status, json.loads(said)["options"]["rpId"]) == (200, PORTAL.partition("://")[2])
    for other in ("https://other.example", "https://madeup.lambda-url.ap-southeast-1.on.aws"):
        assert ask(*began, origin=other)[0] == 403
    assert [ask(path)[2] for path in ("/live", "/ready")] == [b'{"live": true}', b'{"ready": true}']
    assert ["nora" in each.split() for each in (*held, docker("exec", door.name, "ls", "/tmp"))] == [
        False, True]
    assert "connection refused" not in door.log()  # nothing asked before the door was open


def _kept_quiet(said: str) -> bool:
    return not [value for value in ("made-up-owner", "made-up-wrong", MEDIA_KEY, "made-up-role-key")
                if value in said]


def test_a_failed_migration_tells_the_stack_why(run):
    step = run("Migrate", address=OWNER.format(host="db.test").replace("-owner@", "-wrong@"))
    told = step.deploy()
    assert told["Status"] == "FAILED"
    assert "password authentication failed" in told["Reason"]
    assert _kept_quiet(told["Reason"] + step.log())
    assert step.deploy("Delete")["Status"] == "SUCCESS"  # or the stack could not be deleted


@pytest.mark.parametrize(("change", "reason"), [
    (lambda files: files.pop("policy.toml"), "has no policy.toml"),
    (lambda files: files.update({"config.toml": "= broken"}), "TOMLDecodeError"),
    (lambda files: files.update({"secret.toml": ""}), "MEDIA_ENCRYPTION_KEY"),
])
def test_the_log_says_which_setting_keeps_the_door_shut(run, change, reason):
    files = _files()
    change(files)
    door = run("PublicDoor", files=files)
    with pytest.raises(CallFailedError):
        door.get("/live")
    assert reason in door.log() and _kept_quiet(door.log())


ROOM = "-1009000000001"
# What the guide says to put into config.toml for her to answer on Telegram, with Bedrock's model.
ANSWERS = """
[cognition]
timezone = "Asia/Kathmandu"
[platforms.signal]
enabled = false
[platforms.telegram]
enabled = true
webhook = true
account_key = "made-up-bot"
base_url = "http://127.0.0.1:18094"
[media]
comprehension = false
[providers.aws]
api = "bedrock-converse"
region = "ap-southeast-1"
[llm]
provider = "aws"
model = "global.amazon.ergo-1.0"
reasoning_effort = "low"
max_tokens = 16000
defer_tools = true
[llm.limits]
turns = 9
total_tokens = 200000
output_tokens = 20000
[dreamer]
model = "global.amazon.ergo-1.0"
reasoning_effort = "medium"
max_tokens = 16000
[dreamer.budgets.cognition]
turns = 25
total_tokens = 1500000
output_tokens = 40000
[dreamer.budgets.review]
turns = 15
total_tokens = 300000
output_tokens = 20000
[judge]
model = "global.amazon.nova-2-lite-v1:0"
[lessons]
check_max_tokens = 8192
"""


def _hand_over(files: dict, database: dict, image: str) -> None:
    """The people and their rights into the sign-in service, as the guide does once."""
    address = OWNER.format(host="db.test").partition("?")[0].partition("://")[2]
    said = docker(
        "run", "--rm", "-i", "--network", database["network"], "--dns", "127.0.0.1",
        "-v", f"{HERE.parents[1] / 'scripts'}:/app/scripts:ro",
        "-v", f"{database['authority']}:{AUTHORITIES}:ro",
        "-e", "AWS_ACCESS_KEY_ID=made-up", "-e", "AWS_SECRET_ACCESS_KEY=made-up-role-key",
        "-e", f"DATABASE_URL=postgresql+asyncpg://{address}?sslmode=verify-full",
        "--entrypoint", "/app/.venv/bin/python", image, "-c",
        "import json, pathlib, runpy, sys\n"
        "for name, text in json.load(sys.stdin).items():\n"
        "    pathlib.Path('/tmp', name).write_text(text)\n"
        "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')",
        "/app/scripts/managed_identity_handoff.py", "apply", "--identity", "/tmp/identity.toml",
        "--policy", "/tmp/policy.toml", "--region", "ap-southeast-1",
        "--kratos-admin-url", f"https://{GATEWAY}/kratos-admin",
        "--keto-read-url", f"https://{GATEWAY}/keto-read",
        "--keto-write-url", f"https://{GATEWAY}/keto-write", input=json.dumps(files))
    assert "import: complete" in said, said


def test_telegram_calls_and_is_answered_when_the_queue_says_so(
        start, run, database, image, capsys):
    """Both functions as the stack starts them. Only the model, Telegram and AWS are stand-ins."""
    task = start()
    task.serve()
    assert run("Migrate").deploy()["Status"] == "SUCCESS"
    # The example's config.toml with those tables put in, in another zone than AWS's. Her work
    # asks a stand-in for its model, because nothing here speaks as Bedrock does.
    asks_here = ANSWERS.replace('"bedrock-converse"\nregion = "ap-southeast-1"', (
        '"openai-chat-completions"\nbase_url = "http://model.test:9000/v1"\n'
        'api_key_env = "NORA_BRIDGE_TOKEN"'))
    config, here = json.loads(docker(
        "run", "--rm", "-w", "/opt/nora", "--entrypoint", "/app/.venv/bin/python", image, "-c",
        "import json, start, sys, tomlkit\n"
        "def put(ours):\n"
        "    config = tomlkit.parse(sys.argv[1]); start._put(config, tomlkit.parse(ours))\n"
        "    return tomlkit.dumps(config)\n"
        "print(json.dumps([*map(put, sys.argv[2:])]))",
        (HERE.parents[1] / "config.example.toml").read_text(), ANSWERS, asks_here))
    files = _files(**{
        "config.toml": config, "policy.toml": f"""default = "deny"
[units.home]
workspace = "default"
primary = true
[[conversations]]
platform = "telegram"
id = "{ROOM}"
unit = "home"
label = "Home"
persons = ["ash"]
""", "identity.toml": """[persons.ash]
name = "Ash"
[[persons.ash.telegram]]
user_id = "5000000101"
""", "secret.toml": f"""[credentials]
MEDIA_ENCRYPTION_KEY = "{MEDIA_KEY}"
NORA_BRIDGE_TOKEN = "made-up"
TELEGRAM_BRIDGE_CREDENTIAL = "nora_service_{'a' * 43}"
TELEGRAM_BOT_TOKEN = "7000000001:made-up"
TELEGRAM_WEBHOOK_SECRET = "made-up-secret"
NORA_BRIDGE_CORRELATION_KEY = "{'ab' * 32}"
"""})
    update = json.dumps({"update_id": 1, "message": {
        "message_id": 1, "date": int(time.time()), "text": "Nora, hello",
        "chat": {"id": int(ROOM), "type": "supergroup", "title": "Home"},
        "from": {"id": 5000000101, "is_bot": False, "first_name": "Ash"}}})
    events = run("Events", files=files, router=f"{task.name}-router")
    _hand_over(files, database, image)

    def calls(path: str, **headers: str) -> int:
        call = _call("POST", path, update, **{"content-type": "application/json"}, **headers)
        return json.loads(events.invoke(call))["statusCode"]

    before = len(docker("logs", f"{events.name}-gateway"))
    secret = {"x-telegram-bot-api-secret-token": "made-up-secret"}
    assert calls("/telegram") == 401, events.log()
    assert calls("/work", **secret) == calls("/v1/platform/operations", **secret) == 404
    assert json.loads(events.told("queue")) == []
    assert calls("/telegram", **secret) == 200, events.log()
    # All that it asked of AWS and the sign-in service since its start, which its role allows.
    assert "/keto-read/" in (asked := docker("logs", f"{events.name}-gateway")[before:])
    assert not [call for call in re.findall(r'"([A-Z]+ /\S*) HTTP', asked) if not re.match(
        r"(GET|POST) /keto-read/|POST /$|"
        r"POST /bot|POST /v1/traces", call)], asked
    [nudge] = [json.loads(sent["MessageBody"]) for sent in json.loads(events.told("queue"))]
    assert nudge == {"kind": "room", "key": f"telegram:{ROOM}"}
    received = events.started()
    docker("rm", "-f", "-v", events.name, f"{events.name}-aws", f"{events.name}-gateway")

    work = run("Work", files={**files, "config.toml": here}, router=f"{task.name}-router",
               friend="model.test")
    began = time.monotonic()
    assert json.loads(work.invoke(_nudge(**nudge))) == {"state": "done"}, work.log()
    answered = time.monotonic() - began
    assert work.told() == "made-up answer"
    # Her spans left before the answer did, for the stack's own log group, and hold no words.
    traced = work.told("traced")
    assert traced.startswith("b'Spans nora ") and "message_send" in traced
    assert "made-up answer" not in traced and "Nora, hello" not in traced
    assert "+05:45" in work.told("asked")  # the zone in config.toml, where AWS's own is UTC
    began = time.monotonic()
    assert json.loads(work.invoke(_nudge(kind="sweep")))["state"] in ("done", "later")
    swept = time.monotonic() - began
    # Reminders are off here, so what is left is not known. The run still counts as done, or the
    # queue would hold back what follows.
    assert json.loads(work.invoke(_nudge(kind="reminder", key="home"))) == {"state": "unavailable"}
    with capsys.disabled():
        print(f"\nstart: receiver {received:.1f} s, work {work.started():.1f} s; "
              f"answer from a cold start {answered:.1f} s, a sweep {swept:.1f} s, "
              + docker("stats", "--no-stream", "--format", "{{.MemUsage}}", work.name).strip())
