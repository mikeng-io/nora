"""`nora instance prepare`, killed at every place it can be: the same command goes on, to its end.

`Host` is the outside of `prepare.py`: the servers' books, the containers and the files. At each
call it looks whether everything that runs can still log in. Its Compose does what the real one
did."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.instance import cli, prepare
from scripts.instance import release as release_module
from scripts.instance.docker import StepError
from scripts.instance.record import Installation, RefusedError
from scripts.secret_delivery import dotenv

ROOTS = {"POSTGRES_PASSWORD": "the-server's", "RUSTFS_ROOT_PASSWORD": "the-store's"}
SERVICES = {"nora": "MAIN", "public-door": "DOOR", "discord-bridge": "DISCORD_BRIDGE"}
WITH_FILES = ("nora", "public-door")
SERVERS = ("db", "redis", "rustfs")
_REPLACE = Path.replace
RELEASE = type("Release", (), {"image": "image", "model": {"services": {
    "nora": "${NORA_FILES_USER}",
    "redis": {"image": "redis", "entrypoint": "${NORA_ADDED_AGENTS:+}"}}}})()


class KilledError(BaseException):
    """No more of the program after this one."""

NO_RIGHTS_TO_LOAD = ["/bin/sh", "-c", "printf '%s' 'user default off' \"user nq-producer on\""]


class Host:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, releases: bool = False,
                 media: bool = True) -> None:
        self.home = Installation(
            root=root, project="nora", compose=root / "mine.yml", control=root / "control",
            manifest={"version": "v1"} if releases else None)
        root.mkdir()
        self.env = root / ".env"
        (root / "config.toml").write_text(f"[media.rustfs]\nenabled = {str(media).lower()}\n")
        (root / "mine.yml").write_text("{}")
        self.env.write_text("MINE='kept as it is'\n")
        self.roles = {"nora": ROOTS["POSTGRES_PASSWORD"], "monitor": "of-monitor"}
        self.owner, self.users = "nora", {"root": ROOTS["RUSTFS_ROOT_PASSWORD"]}
        self.buckets = {"nora-media"} if media else set()
        self.configured, self.connections, self.keeper = "100", "100", False
        self.told, self.now = False, 0.0
        self.redis_start = ["/bin/sh", "-c", "printf '%s' 'user default off resetpass ~* &* +@all'"]
        #: Whose definition cannot start, and who is unwell as soon as it is started anew.
        self.broken: set[str] = set()
        self.turns_ill: set[str] = set()
        self.boxes = {name: {**self.made_of(name), "status": "running"}
                      for name in (*SERVICES, *SERVERS)}
        # One that a deployment made to run once: it is never started, and holds the password. And
        # one of `compose run nora …` that was killed: it is called nora, and is no part of her.
        self.aside = {"ory-provision": self.made_of("ory-provision"),
                      "nora-nora-run-1": self.made_of("nora", oneoff=True)}
        self.boxes |= self.aside
        self.more: dict[str, Any] = {}
        #: A file in `compose.d/` over a service that the release has in a part of its own.
        self.lies_over_a_part = False
        self.calls: list[str] = []
        self.kill_at, self.fail, self.dead, self.made = 0, "", False, 0
        self._patch(monkeypatch)

    # --- what is true ---

    def given_to(self, service: str) -> dict[str, str]:
        given = dotenv(self.env)
        if service not in SERVICES:
            return {"loads": given.get("NORA_ADDED_AGENTS", "")} if service == "redis" else ROOTS
        made = {"DATABASE_URL": given.get(f"NORA_{SERVICES[service]}_DATABASE_URL") or
                f"postgresql+asyncpg://nora:{ROOTS['POSTGRES_PASSWORD']}@db/nora"}
        if service in WITH_FILES:
            made |= {"RUSTFS_ROOT_USER": given.get("NORA_FILES_USER") or "root",
                     "RUSTFS_ROOT_PASSWORD": given.get("NORA_FILES_PASSWORD")
                     or ROOTS["RUSTFS_ROOT_PASSWORD"]}
        return made

    def made_of(self, service: str, *, oneoff: bool = False) -> dict[str, Any]:
        return {"service": service, "status": "created", "oneoff": oneoff,
                "ill": service in self.turns_ill, "broken": service in self.broken,
                "env": self.given_to(service)}

    def runs(self, service: str) -> dict[str, Any] | None:
        return next((box for box in self.boxes.values() if box["service"] == service
                     and box["status"] == "running"), None)

    def look(self) -> None:
        """Whoever runs logs in with what it was started with, whenever it has to do so anew."""
        for service in SERVICES:
            if box := self.runs(service):
                login, password = prepare.login_of(box["env"]["DATABASE_URL"])
                assert self.roles.get(login) == password, f"{service} is shut out of PostgreSQL"
                if service in WITH_FILES:
                    assert self.users.get(box["env"]["RUSTFS_ROOT_USER"]) == box["env"][
                        "RUSTFS_ROOT_PASSWORD"], f"{service} is shut out of the object store"

    def call(self, name: str) -> None:
        if self.dead:
            raise KilledError
        self.calls.append(name)
        self.look()
        if self.kill_at == len(self.calls):
            self.dead = True
            raise KilledError
        if self.fail and self.fail in name:
            self.fail = ""
            raise StepError(f"{name} failed")

    def again(self, *, kill_at: int = 0, fail: str = "") -> None:
        self.calls, self.kill_at, self.fail, self.dead = [], kill_at, fail, False

    # --- Docker ---

    # As seen on 5.5.0 and 5.8.1. Killed while it replaces a container, Compose leaves the new one
    # made beside the old, and its next `up` starts nothing. One that cannot start stays made too,
    # by itself, and the next `up` starts it, or makes it again where its definition is another.
    def up(self, services: list[str], *, force: bool) -> None:
        behind = []
        for service in services:
            ours = [box for box in self.boxes.values()
                    if box["service"] == service and not box["oneoff"]]
            if len(ours) > 1:
                continue  # as seen: it says that all is well and starts nothing
            if not ours or force or (ours[0]["env"], ours[0]["broken"]) != (
                    self.given_to(service), service in self.broken):
                behind.append(service)
            elif ours[0]["status"] != "running":
                self.start(service)
        for service in behind:
            self.boxes[f"0123456789ab_{service}"] = self.made_of(service)
            self.call(f"stop {service}")
            if service in self.boxes:
                self.boxes[service]["status"] = "exited"
            self.call(f"remove {service}")
            self.boxes[service] = self.boxes.pop(f"0123456789ab_{service}")
        for service in behind:
            self.start(service)

    def start(self, name: str) -> None:
        self.call(f"start {name}")
        if self.boxes[name]["broken"]:
            raise StepError(f"{name} cannot start")
        self.boxes[name]["status"] = "running"

    def deploy(self) -> None:
        """What the release wrapper does for the first agent, with the same first step."""
        release_module.clear_unstarted("nora", SERVICES)
        self.up(list(SERVICES), force=False)
        self.told = True

    def docker(self, *words: str, step: str, env: Any = None, given: str = "", **_: Any) -> str:
        if "printenv" in words:
            return ROOTS[words[-1]] + "\n"
        if words[0] == "compose":
            if words[words.index("-f") + 1] == "-":
                assert [*json.loads(given)["services"]] == [words[-1]] == ["redis"]
            else:
                assert words[words.index("-f") + 1].endswith("mine.yml"), "not as it was started"
                if self.lies_over_a_part and "--no-consistency" not in words:
                    raise StepError('service "portal" has neither an image nor a build context')
            if "--services" in words:
                return " ".join([*SERVICES, *SERVERS, "signal-bridge"])
            if "config" in words:
                return self._resolved(env)
            self.up([word for word in words[words.index("never") + 1:] if word[0] != "-"],
                    force="--force-recreate" in words)
        elif words[0] == "ps":
            asked = [word.split("=", 1) for word in words if "=" in word]
            beside = "com.docker.compose.service" in words[-1]
            return "\n".join(f"{name} {box['service']}" if beside else name
                             for name, box in self.boxes.items() if all(
                (kind == "label" and value in ("com.docker.compose.project=nora",
                                              f"com.docker.compose.service={box['service']}",
                                              f"com.docker.compose.oneoff={box['oneoff']}"))
                or (kind, value) == ("status", box["status"]) for kind, value in asked))
        elif words[0] == "rm":
            self.call(" ".join(words))
            for name in words[1:]:
                assert self.boxes.pop(name)["status"] != "running"
        elif words[0] == "start":
            self.start(words[1])
        else:
            [name] = [word for word in words if word in self.boxes]
            self.call(f"{words[0]} {name}")
            if words[0] == "rename":
                self.boxes[words[2]] = self.boxes.pop(name)
            elif words[0] == "restart":
                self.boxes[name]["status"] = "exited"
                self.call(f"started again {name}")
            if words[0] == "stop":
                self.boxes[name]["status"] = "exited"
            elif words[0] == "restart":
                self.boxes[name]["status"] = "running"
        if words[0] in ("start", "restart"):
            self.connections = self.configured
        return ""

    def _resolved(self, env: dict[str, str]) -> str:
        whole = self.env.read_text()
        self.env.write_text(whole + "".join(f"{name}={value}\n" for name, value in env.items()))
        services = {name: {"environment": self.given_to(name)} for name in (*SERVICES, "redis")}
        self.env.write_text(whole)
        door = {"public-door": services.pop("public-door")}  # as the release has it
        door["public-door"]["environment"] = [
            f"{key}={value}" for key, value in door["public-door"]["environment"].items()]
        return json.dumps({"services": services, "x-nora-portal": {"services": door},
                           "x-nora-more": {"services": self.more}, "x-nora-issuer-host": True,
                           "x-nora-ory": {"services": {
                               name: {"networks": ["ory"]} for name in WITH_FILES}}})

    def inspect(self, _kind: str, *names: str) -> list[dict[str, Any]]:
        return [{"Name": f"/{name}", "State": {
                    "Status": box["status"], "Running": box["status"] == "running",
                    "Health": {"Status": "unhealthy" if box["ill"] else "healthy"}},
                 "Mounts": [{"Destination": "/app/instances"}] if self.told else [],
                 "NetworkSettings": {"Networks": {"nora": {"IPAddress": name}}},
                 "Config": {"Image": "redis", "Entrypoint": self.redis_start, "Labels": {
                     "com.docker.compose.service": box["service"],
                     "com.docker.compose.oneoff": str(box["oneoff"]),
                     "com.docker.compose.project.config_files": str(self.home.compose)},
                     "Env": [f"{key}={value}" for key, value in box["env"].items()]}}
                for name in names for box in [self.boxes[name]]]

    def _patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        host = self

        class Postgres:
            superuser, container, home = "nora", "db", host.home

            def __init__(self, home: Installation) -> None:
                if not host.runs("db"):
                    raise RefusedError("PostgreSQL does not run")

            def address(self, _database: str) -> str:
                return ""

            def close_all(self) -> None:
                host.call("close the databases")

            def room(self) -> int:
                return int(host.connections) - 120

            def takes(self, login: str, password: str, _database: str) -> bool:
                return host.roles.get(login) == password

            def run(self, sql: str, **_: Any) -> str:
                return host.sql(sql)

        class Objects:
            def __init__(self, home: Installation) -> None: ...

            def there(self, bucket: str) -> bool:
                return bucket in host.buckets

            def make(self, bucket: str, user: str, password: str) -> None:
                host.call("make the bucket")
                host.buckets.add(bucket)
                host.call("make its user")
                host.users[user] = password

            def opens(self, user: str, password: str, _bucket: str) -> bool:
                return host.users.get(user) == password

        class Queue:
            container = "redis"

            def __init__(self, home: Installation) -> None:
                if not host.runs("redis"):
                    raise RefusedError("Redis does not run")

            def make_keeper(self) -> None:
                host.call("make the keeper")
                host.keeper = True

            def shared(self) -> bool:
                return host.runs("redis")["env"]["loads"] == "1" and host.keeper

        for module in (prepare, release_module):
            monkeypatch.setattr(module, "docker", self.docker)
            monkeypatch.setattr(module, "inspect", self.inspect)
        monkeypatch.setattr(prepare, "Postgres", Postgres)
        monkeypatch.setattr(prepare, "Objects", Objects)
        monkeypatch.setattr(prepare, "Queue", Queue)
        monkeypatch.setattr(prepare.neighbours, "tell_all", lambda _home: self.call("tell"))
        monkeypatch.setattr(prepare.neighbours, "read_by_the_first", lambda _home: self.told)
        monkeypatch.setattr(prepare, "named", lambda _kind, *filters: self.docker(
            "ps", *filters, step="").split())
        monkeypatch.setattr(prepare, "labelled", lambda *_: list(self.boxes))
        monkeypatch.setattr(prepare, "server", lambda _project, service: service if self.runs(
            service) else None)
        monkeypatch.setattr(prepare, "migrate", lambda *_, **__: self.call("migrate"))
        monkeypatch.setattr(prepare, "nora_at_database", self.make_logins)
        monkeypatch.setattr(prepare, "new_password", lambda: f"made-{self.made + 1}")
        monkeypatch.setattr(prepare, "checked_with", lambda password: password)

        def sleep(seconds: float) -> None:
            self.now += seconds
        monkeypatch.setattr(prepare.time, "sleep", sleep)
        monkeypatch.setattr(prepare.time, "monotonic", lambda: self.now)

        def step(path: Path, target: Path) -> Any:
            self.call(f"replace {target.name}")
            return _REPLACE(path, target)
        monkeypatch.setattr(Path, "replace", step)

    def sql(self, sql: str) -> str:
        if "nspowner" in sql:
            return self.owner
        if sql == "SELECT 1":
            return ""
        self.call(" ".join(sql.split())[:50])
        if found := re.search(r"ALTER SYSTEM SET max_connections = (\d+)", sql):
            self.configured = found[1]
        elif "CREATE ROLE" in sql:
            self.roles.setdefault("nora_owner", "none yet")
        elif found := re.search(r"ALTER ROLE nora_owner PASSWORD '(.+)'", sql):
            self.made += 1
            self.roles["nora_owner"] = found[1]
        elif "ALTER SCHEMA public OWNER TO nora_owner" in sql:
            self.owner = "nora_owner"
        return ""

    def make_logins(self, *_: Any, **__: Any) -> str:
        self.call("make the logins")
        self.made += 1
        self.roles |= {f"nora_{process}": f"made-{self.made}" for process in prepare.PROCESSES}
        return "\n".join(f'NORA_{process.upper()}_DATABASE_URL = "postgresql+asyncpg://nora_'
                         f'{process}:made-{self.made}@db:5432/nora"'
                         for process in prepare.PROCESSES)


@pytest.fixture(params=["compose", "compose without files", "releases"])
def new(request: pytest.FixtureRequest, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> Callable[[], Host]:
    def make() -> Host:
        make.count += 1
        return Host(tmp_path / str(make.count), monkeypatch,
                    releases=request.param == "releases", media="without" not in request.param)
    make.count = 0
    return make


@pytest.fixture
def host(new: Callable[[], Host]) -> Host:
    return new()


def _command(host: Host) -> bool:
    """As `nora instance prepare` does it, and on a release host with the deployment it asks for."""
    if prepare.begun(host.home):
        prepare.start_servers(host.home)
        if not prepare.missing(host.home):
            return True
    else:
        prepare.refuse(host.home, RELEASE)
    if prepare.prepare(host.home, RELEASE):
        return True
    assert host.home.manifest
    host.deploy()
    return False


def _ready(host: Host) -> None:
    for _ in range(2):
        if _command(host):
            break
    host.look()
    assert prepare.missing(host.home) == []
    assert host.owner == "nora_owner" and host.connections == "360"
    assert all(host.boxes[name]["status"] == "created" for name in host.aside)
    hers = {name: box for name, box in host.boxes.items() if name not in host.aside}
    assert sorted(hers) == sorted([*SERVICES, *SERVERS]), "one has a name of Compose's own"
    assert all(box["status"] == "running" for box in hers.values())
    text = json.dumps([host.boxes[service] for service in SERVICES])
    assert not [root for root in ROOTS.values() if root in text]
    assert host.env.read_text().startswith("MINE='kept as it is'\n")


def _killed(host: Host, at: int) -> bool:
    host.again(kill_at=at)
    try:
        _ready(host)
    except KilledError:
        host.again()
        return True
    return False


def test_it_is_done_once_and_then_there_is_nothing_left_to_do(host):
    _ready(host)
    host.again()
    assert _command(host) is True
    assert host.calls == []


def test_killed_anywhere_the_same_command_goes_on_and_ends_ready(new):
    at = 0
    while _killed(host := new(), at := at + 1):
        _ready(host)
    assert at > 25


def test_killed_twice_it_goes_on_all_the_same(new):
    for first in range(1, 40):
        second = 0
        while _killed(host := new(), first) and _killed(host, second := second + 1):
            _ready(host)


def test_a_step_that_fails_leaves_her_running_and_the_same_command_goes_on(new):
    host, told = new(), 0
    _ready(host)
    for name in dict.fromkeys(host.calls):
        host = new()
        host.again(fail=name)
        try:
            _ready(host)  # giving the tables their owner waits for a lock, and tries again itself
        except StepError:
            told += 1
        assert host.fail == "", "nothing failed"
        host.look()
        _ready(host)
    assert told > 15


def test_before_its_lines_stand_nothing_of_hers_has_changed(new):
    at = 0
    while _killed(host := new(), at := at + 1) and not prepare.begun(host.home):
        assert all(host.runs(service) for service in (*SERVICES, *SERVERS))
        assert host.connections == "100"
    assert at > 5


def test_one_that_cannot_start_is_told_and_stops_no_later_run_once_it_is_mended(host):
    """What Compose tried and could not start stays made, and by itself can never be started."""
    host.broken = {"discord-bridge"}
    for _ in range(2):
        with pytest.raises(StepError, match="discord-bridge cannot start"):
            _ready(host)
        assert host.boxes["discord-bridge"]["status"] == "created"
    host.broken = set()
    _ready(host)


def test_one_that_turns_unwell_by_the_change_is_named_until_it_is_well(host, monkeypatch):
    monkeypatch.setattr(cli, "Release", lambda _home: RELEASE)
    asked = cli.parser().parse_args(["instance", "add", "tim", "--address", "https://tim.example"])
    host.turns_ill = {"discord-bridge"}
    for _ in range(2):  # the second run finds everything done, and must not say so
        with pytest.raises(StepError, match="discord-bridge of the first agent is not well"):
            _ready(host)
    assert prepare.missing(host.home) == ["discord-bridge is not well, or still starting"]
    with pytest.raises(RefusedError, match="discord-bridge is not well"):
        cli.add(host.home, asked)
    host.boxes["discord-bridge"]["ill"] = False
    _ready(host)


def test_whoever_stops_before_the_deployment_is_told_that_the_next_one_switches_her(
    host, monkeypatch, capsys,
):
    monkeypatch.setattr(cli, "Release", lambda _home: RELEASE)
    asked = cli.parser().parse_args(["instance", "prepare", "--yes"])
    assert cli.prepare_first(host.home, asked) == 0
    said = capsys.readouterr().out
    assert ("the next release that comes by itself switches her" in said) is bool(
        host.home.manifest)


@pytest.mark.parametrize("ill", ["discord-bridge", "nora"])
def test_one_that_is_not_well_beforehand_is_named_and_nothing_is_changed(host, ill):
    host.boxes[ill]["ill"] = True
    before = host.env.read_text()
    with pytest.raises(RefusedError, match=f"{ill} of the first agent is not well"):
        _command(host)
    assert host.calls == [] and host.env.read_text() == before


def test_a_redis_that_starting_anew_would_give_old_messages_is_left_alone(host):
    host.redis_start = NO_RIGHTS_TO_LOAD
    before = host.env.read_text()
    with pytest.raises(RefusedError, match="no rights to load its own file"):
        _command(host)
    assert host.calls == [] and host.env.read_text() == before


@pytest.mark.parametrize("status", ["running", "exited"])
def test_going_on_after_a_run_was_cut_short_leaves_such_a_redis_alone_as_well(host, status):
    _ready(host)
    host.again()
    host.keeper, host.redis_start = False, NO_RIGHTS_TO_LOAD
    host.boxes["redis"]["status"] = status
    assert prepare.begun(host.home)
    with pytest.raises(RefusedError, match="no rights to load its own file"):
        _command(host)
    assert not [call for call in host.calls if "redis" in call or "keeper" in call]
    assert host.boxes["redis"]["status"] == status


def test_a_process_that_would_keep_a_servers_password_is_named_before_anything_changes(host):
    host.boxes["exporter"] = {**host.made_of("exporter"), "status": "running", "env": {
        "DATABASE_URL": f"postgresql://nora:{ROOTS['POSTGRES_PASSWORD']}@db"}}
    with pytest.raises(RefusedError, match="exporter holds a server's own password"):
        _command(host)
    assert host.calls == []


def test_every_part_of_the_release_that_names_a_process_is_looked_at(host):
    host.more = {"nora": {"environment": {"PGPASSWORD": ROOTS["POSTGRES_PASSWORD"]}}}
    with pytest.raises(RefusedError, match="nora holds a server's own password"):
        _command(host)
    assert host.calls == []


@pytest.mark.parametrize("services", [
    {"nora": "", "redis": {"image": "redis", "entrypoint": "${NORA_ADDED_AGENTS:+}"}},
    {"nora": "${NORA_FILES_USER}", "redis": {"image": "redis"}}])
def test_a_release_that_has_no_room_for_another_is_refused_before_anything(host, services):
    older = type("Release", (), {"model": {"services": services}})()
    with pytest.raises(RefusedError, match="newer"):
        prepare.refuse(host.home, older)
    assert host.calls == []


def test_lines_that_would_not_be_read_back_never_take_the_files_place(host, monkeypatch):
    before = host.env.read_text()
    monkeypatch.setattr(prepare, "_BEGIN", "# mark\nMINE=other")
    with pytest.raises(StepError, match="would not say what it should"):
        _command(host)
    assert host.env.read_text() == before
    assert not list(host.home.root.glob("..env*"))


def _operators_own(host: Host, *lost: str) -> None:
    host.make_logins()
    host.env.write_text(host.env.read_text() + "".join(
        f"NORA_{process.upper()}_DATABASE_URL=postgresql+asyncpg://nora_{process}:made-1@db/nora\n"
        for process in prepare.PROCESSES if process not in lost))
    for service in SERVICES:
        host.boxes[service]["env"] = host.given_to(service)
    host.again()


def test_logins_that_the_operator_made_are_used_and_stay(host):
    _operators_own(host)
    _ready(host)
    assert host.roles["nora_main"] == "made-1" and "make the logins" not in host.calls


def test_where_only_some_logins_work_none_is_renewed_under_what_runs(host):
    _operators_own(host, "door")
    with pytest.raises(RefusedError, match="NORA_DOOR_DATABASE_URL is not one that does"):
        _command(host)
    host.look()
    assert host.calls == []


def test_logins_that_run_and_stand_in_no_file_are_not_renewed(host):
    _operators_own(host)
    host.env.write_text("MINE='kept as it is'\n")
    with pytest.raises(RefusedError, match="would shut out what runs"):
        _command(host)
    assert host.calls == []


def test_a_restored_database_that_knows_no_login_gets_them_again(host):
    _ready(host)
    host.owner, host.configured, host.connections = "nora", "100", "100"
    host.roles = {"nora": ROOTS["POSTGRES_PASSWORD"]}
    for service in SERVICES:  # none runs while a database is restored
        host.boxes[service]["status"] = "exited"
    assert set(prepare.missing(host.home)) >= {"her tables have no owner of their own"}
    prepare.start_servers(host.home)
    prepare.prepare(host.home, RELEASE)
    host.up(list(SERVICES), force=False)
    _ready(host)


def test_one_that_runs_on_another_login_than_its_line_says_is_not_ready(host):
    _ready(host)
    host.env.write_text(re.sub("nora_door:made-[0-9]+@", "nora_door:newer@", host.env.read_text()))
    assert prepare.missing(host.home) == [
        "public-door has not started on a login of its own"]


def test_after_the_way_back_of_the_guide_it_can_be_done_again(host):
    _ready(host)
    host.env.write_text("MINE='kept as it is'\n")
    host.up(list(SERVICES), force=False)
    host.look()
    assert "nora, public-door has not started" in "; ".join(prepare.missing(host.home)).replace(
        "discord-bridge, ", "")
    _ready(host)


def test_a_redis_that_was_made_anew_takes_other_agents_again(host):
    _ready(host)
    host.keeper = False
    assert prepare.missing(host.home) == ["Redis takes no other agent's users"]
    _ready(host)


@pytest.mark.parametrize("new", ["releases"], indirect=True)
def test_on_a_release_host_the_deployment_alone_replaces_her_processes(host):
    assert host.home.manifest
    before = {service: dict(host.boxes[service]) for service in SERVICES}
    assert prepare.prepare(host.home, RELEASE) is False
    assert {service: host.boxes[service] for service in SERVICES} == before
    host.deploy()
    assert prepare.prepare(host.home, RELEASE) is True


def test_nobody_is_added_before_all_is_ready_and_adding_never_touches_the_first(host, monkeypatch):
    monkeypatch.setattr(cli, "Release", lambda _home: RELEASE)
    asked = cli.parser().parse_args(["instance", "add", "tim", "--address", "https://tim.example"])
    with pytest.raises(RefusedError, match=r"not ready.*instance prepare") as told:
        cli.add(host.home, asked)
    assert "\n" not in str(told.value) and host.calls == []
    _ready(host)

    def built(*_: Any) -> None:
        raise RefusedError("as far as here")
    monkeypatch.setattr(cli, "check_free", built)
    host.again()
    with pytest.raises(RefusedError, match="as far as here"):
        cli.add(host.home, asked)
    assert host.calls == []


def test_the_operators_own_files_lie_over_a_release_as_its_wrapper_does_it(host):
    own = host.home.root / "compose.d"
    own.mkdir()
    (own / "logs.yaml").write_text("{}")
    named = [word for word in prepare.first_compose(host.home) if word.endswith("yaml")]
    assert named == ([str(own / "logs.yaml")] if host.home.manifest else [])


@pytest.mark.parametrize("new", ["releases"], indirect=True)
def test_a_file_of_the_operators_over_the_web_app_or_ory_stops_nothing(host):
    host.lies_over_a_part = True
    _ready(host)
