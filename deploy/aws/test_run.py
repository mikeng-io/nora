"""The written template's own task, run here against a PostgreSQL with TLS. It needs Docker:
`uv run pytest test_run.py`. CI does not run it."""

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid

import pytest

AUTHORITIES = "/etc/ssl/certs/ca-certificates.crt"
OWNER = "postgresql://nora_owner:made-up-owner@{host}:5432/nora?sslmode=require&channel_binding=require"
SECRETS = {"KratosPassword": "k" * 16 + "Kp3" * 5, "KetoPassword": "t" * 16 + "Tp4" * 5,
           "KratosSecret": "s" * 16 + "Sd5" * 5}


def docker(*args: str, check: bool = True, **more) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=180, **more)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout + done.stderr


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
        env = {e["Name"]: e["Value"] for e in made.get("Environment", [])}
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


@pytest.fixture(scope="module")
def database(containers, tmp_path_factory):
    """PostgreSQL for `db.test`, signed by an authority of its own, with an owner like Neon's:
    no superuser, but one who may make roles and databases."""
    there, name = tmp_path_factory.mktemp("tls"), f"nora-aws-db-{uuid.uuid4().hex[:8]}"
    (there / "name.cnf").write_text("subjectAltName=DNS:db.test\n")
    for command in (
        "req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=made-up-authority "
        "-keyout ca.key -out ca.pem",
        "req -newkey rsa:2048 -nodes -subj /CN=db.test -keyout server.key -out server.csr",
        "x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 "
        "-extfile name.cnf -out server.pem",
    ):
        subprocess.run(["openssl", *command.split()], cwd=there, check=True, capture_output=True)
    docker("network", "create", name)
    docker("create", "--name", name, "--network", name, "--network-alias", "db.test",
           "--network-alias", "other.test", "-e", "POSTGRES_PASSWORD=made-up-superuser",
           "--entrypoint", "/bin/sh", containers["prepare"]["Image"], "-c",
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
