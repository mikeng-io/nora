"""Read back what a deploy actually did, against every container on the image.

**The failure this exists for.** `presence` and `analytics` run `nora:latest`
— the SAME image as `nora`, a different command. A `docker compose up -d
--force-recreate nora` recreates one of the three, so the other two keep
running whatever image they were created from. When `config.toml` gains keys a
stale image's schema predates, the stale containers reject them
(`extra_forbidden`) and enter a restart loop. Nothing in the deploy path looks.

**And detection is not the problem.** `TargetDown` fires, Alertmanager routes
it, and the bridge delivers it to Discord. It is not acted on because
`PlatformSilent` trips on 900s of ordinary quiet and flaps all day, so the
channel delivers every ~25 minutes and a multi-day outage is invisible inside
it — the exact failure `deploy/alertmanager/alertmanager.yml` predicts in its
own comment: *"a repeat every few minutes is how an alert channel becomes a
muted one."*

So this is a READ-BACK at the moment of deploy, not another alert. An alert
competes for attention that is already exhausted; a check that fails the deploy
does not. Two questions, both answerable in a second, neither answerable by the
thing being checked:

1. **Is every container that runs this image actually ON the image that was
   just built?** A container recreated last week reports `Image: nora:latest`
   in `docker ps` while running a different image ID, and that display is why
   the skew is invisible.
2. **Is it up and healthy, a grace period after the recreate?** A container
   that parses the config wrongly does not fail the recreate — it exits, and
   `docker compose up` has already returned success by then. `running` is not
   enough: a crash loop is `running` between restarts. So a container with a
   healthcheck must reach `healthy` within `--healthy-timeout`, and any
   restart since the recreate fails the deploy.

Usage, after `scripts/build-image.sh` and the recreate:

    python3 scripts/verify-deploy.py            # nora:latest
    python3 scripts/verify-deploy.py --image nora:v4 --settle 30

Exits non-zero on skew or on any container not running, so it can be the last
line of a deploy and mean something.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time

DEFAULT_IMAGE = "nora:latest"
DEFAULT_SETTLE_SECONDS = 20
DEFAULT_HEALTHY_TIMEOUT_SECONDS = 240


def _docker(*args: str) -> str:
    r = subprocess.run(  # noqa: S603 - fixed argv
        ["docker", *args], capture_output=True, text=True, check=False,  # noqa: S607
    )
    if r.returncode:
        raise SystemExit(f"docker {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def image_id(image: str) -> str:
    out = _docker("image", "inspect", image, "--format", "{{.Id}}").strip()
    if not out:
        raise SystemExit(f"no such image: {image}")
    return out


def containers_for(image: str) -> list[dict]:
    """Every container that ASKED for this image, running or not.

    The membership test is `Config.Image` — the reference given at create time,
    which stays `nora:latest` however far the tag has since moved. The
    alternatives each miss the case this check exists for:

    - `--filter ancestor=` resolves the tag to an ID and matches on that, so a
      container on the STALE image is exactly what it excludes.
    - `docker ps --format {{.Image}}` prints a DISPLAY value: after a retag it
      may resolve to some other tag of the old ID, or to a bare ID, so a
      stale container may not appear at all and the check would report
      "nothing to verify" for the case it exists to catch.
    - `.Image` (the container's resolved ID) is what we compare AGAINST; using
      it to select would make the check tautological.

    `-a` and not only running: a container in a restart loop spends most of its
    life not running, and that is the case this exists for.
    """
    names = _docker("ps", "-a", "--format", "{{.Names}}").split()
    if not names:
        return []
    raw = _docker("container", "inspect", *names)
    out = []
    for c in json.loads(raw):
        if c["Config"]["Image"] != image:
            continue
        out.append({
            "name": c["Name"].lstrip("/"),
            "image_id": c["Image"],
            "declared": c["Config"]["Image"],
            "running": c["State"]["Running"],
            "health": (c["State"].get("Health") or {}).get("Status", "none"),
            "restarts": c["RestartCount"],
        })
    return sorted(out, key=lambda c: c["name"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument("--settle", type=int, default=DEFAULT_SETTLE_SECONDS,
                    help="seconds to wait before reading, so a crash loop has "
                         "time to show itself (default 20)")
    ap.add_argument("--healthy-timeout", type=int, default=DEFAULT_HEALTHY_TIMEOUT_SECONDS,
                    help="seconds to wait for every container with a healthcheck "
                         "to report healthy (default 240)")
    args = ap.parse_args(argv)

    want = image_id(args.image)
    if args.settle:
        time.sleep(args.settle)
    rows = containers_for(args.image)
    # Wait for `starting` to resolve. A container can read `running` with
    # health=starting and restarts>0 while crash-looping on a refused startup.
    # `running` is a moment between restarts; only `healthy` is the process
    # having come up.
    deadline = time.monotonic() + args.healthy_timeout
    while (
        any(c["health"] == "starting" and c["restarts"] == 0 for c in rows)
        and time.monotonic() < deadline
    ):
        time.sleep(3)
        rows = containers_for(args.image)
    if not rows:
        print(f"no container declares {args.image} — nothing to verify", file=sys.stderr)
        return 2

    bad: list[str] = []
    print(f"{args.image} = {want[:19]}")
    for c in rows:
        stale = c["image_id"] != want
        # A recreate starts the count at 0, so any restart since is a crash.
        down = (
            not c["running"] or c["restarts"] > 0
            or c["health"] in ("unhealthy", "starting")
        )
        mark = "STALE" if stale else ("DOWN" if down else "ok")
        print(
            f"  {mark:<5} {c['name']:<16} image={c['image_id'][:19]} "
            f"running={c['running']} health={c['health']} restarts={c['restarts']}"
        )
        if stale:
            bad.append(
                f"{c['name']} still runs a different image than {args.image}. "
                "It declares the same tag, so `docker ps` shows no difference. "
                f"Recreate it: docker compose up -d --force-recreate {c['name']}"
            )
        elif down:
            bad.append(
                f"{c['name']} is not up: running={c['running']} "
                f"health={c['health']} restarts={c['restarts']}. "
                f"Read why: docker logs {c['name']} --tail 30"
            )
    if bad:
        print("\nDEPLOY IS NOT DONE:", file=sys.stderr)
        for line in bad:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print(f"\nall {len(rows)} container(s) on the built image and running")
    return 0


def containers_for_services(project: str, services: set[str]) -> list[dict]:
    """Select the expected cohort by identity BEFORE comparing image digests."""
    names = _docker("ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
                    "--format", "{{.Names}}").split()
    if not names:
        return []
    rows = []
    for c in json.loads(_docker("container", "inspect", *names)):
        labels = c["Config"].get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if labels.get("com.docker.compose.project") != project or service not in services:
            continue
        rows.append({
            "service": service, "container_id": c["Id"], "image_id": c["Image"],
            "running": c["State"]["Running"], "restarts": c["RestartCount"],
            "health": (c["State"].get("Health") or {}).get("Status", "none"),
        })
    return rows


def finish(project: str, services: set[str]) -> list[str]:
    """Start what Compose had made and not started when it was killed, in the place of the old one.
    Its own next `up` may start nothing and say so to nobody, and leaves the new one another name
    (5.5.0, 5.8.1). Until it runs, it alone tells that the service was meant to."""
    begun = []
    ours = ("ps", "-a", "--format", "{{.Names}}", "--filter",
            f"label=com.docker.compose.project={project}", "--filter")
    for name in _docker(*ours, "status=created").split():
        [made] = json.loads(_docker("container", "inspect", name))
        service = made["Config"]["Labels"].get("com.docker.compose.service")
        if service not in services:
            continue
        for old in _docker(*ours, f"label=com.docker.compose.service={service}").split():
            if old != name:
                _docker("stop", old)
                _docker("rm", old)
        if (own := re.sub("^[0-9a-f]{12}_", "", name)) != name:
            _docker("rename", name, own)
        _docker("start", own)
        begun.append(service)
    return begun


def service_errors(rows: list[dict], expected: dict[str, str],
                   baseline: dict[str, int] | None = None) -> list[str]:
    errors = []
    for service, want in sorted(expected.items()):
        found = [r for r in rows if r["service"] == service]
        if len(found) != 1:
            errors.append(f"{service}: expected exactly one container, found {len(found)}")
            continue
        row = found[0]
        if row["image_id"] != want:
            errors.append(f"{service}: image differs from release")
        elif (not row["running"] or row["restarts"] > (baseline or {}).get(
                row.get("container_id", ""), 0) or row["health"] not in ("healthy", "none")):
            errors.append(f"{service}: not healthy without new restarts")
    return errors


NORA_SERVICE = "nora"
NORA_HEALTH_URL = "http://127.0.0.1:9100/health"


def _degraded(entry: dict) -> bool:
    return entry.get("state") == "degraded" or bool(entry.get("degraded"))


def _platform_warning(name: str, entry: dict) -> str | None:
    """One platform's line, None when nothing is to be said of it."""
    if entry.get("state") == "not_set_up":
        return (f"WARNING: platform {name} is not set up: it has never had an account, so it waits"
                " — nothing to mend unless it should have one")
    if entry.get("detail") in ("account_lost", "account_unread"):
        lost = ("HAS LOST ITS ACCOUNT" if entry["detail"] == "account_lost"
                else "has no account, and her record could not say whether it had one")
        return (f"WARNING: platform {name} {lost}: it hears and sends nothing and does not come"
                " back by itself — connect it again")
    if not (_degraded(entry) or entry.get("connected") is False):
        return None
    return (f"WARNING: platform {name} is {'degraded' if _degraded(entry) else 'not connected'}"
            f" ({entry.get('detail') or 'no reason given'})"
            " — Nora is healthy and serving the other platforms; it rejoins by itself")


def platform_warnings(rows: list[dict]) -> list[str]:
    """WARNING lines for every platform Nora's `/health` tells as away. Never a failure: she serves
    the others, and the release did not cause it (docs/design/platform/liveness.md «Gaps and
    visibility»). The container's own healthcheck decided already, so an unread body warns too."""
    nora = [r for r in rows if r.get("service") == NORA_SERVICE]
    if not nora:
        return []
    try:
        body = json.loads(_docker(
            "exec", nora[0]["container_id"], "curl", "-sS", "--max-time", "5",
            NORA_HEALTH_URL))
    # Any failure — including the Komodo wrapper's own `CommandError` around
    # `_docker` — is a warning: this read is optional, the container decided.
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return [f"WARNING: could not read Nora's /health for platform state: {exc}"]
    platforms = body.get("platforms") if isinstance(body, dict) else None
    if not isinstance(platforms, dict):
        return ["WARNING: Nora's /health carried no platforms block"]
    computer = body.get("computer")
    warnings = [] if not (isinstance(computer, dict) and computer.get("state") == "degraded") else [
        f"WARNING: the scoped computer is degraded ({computer.get('detail') or 'no reason given'})"
        " — Nora is healthy; every scope reads as unavailable until it is fixed"
    ]
    return warnings + [
        line for name, entry in sorted(platforms.items())
        if isinstance(entry, dict) and (line := _platform_warning(name, entry))
    ]


def verify_services(project: str, images: dict[str, str], *, settle: int = 20,
                    timeout: int = 300, baseline: dict[str, int] | None = None) -> None:
    """Read every named service, including missing or previous-release containers."""
    expected = {service: image_id(image) for service, image in images.items()}
    time.sleep(settle)
    deadline = time.monotonic() + timeout
    while True:
        rows = containers_for_services(project, set(images))
        errors = service_errors(rows, expected, baseline)
        if not errors:
            print(f"VERIFIED: all {len(images)} release services on expected images and healthy")
            for warning in platform_warnings(rows):
                print(warning)
            return
        if any(row["restarts"] > (baseline or {}).get(row.get("container_id", ""), 0)
               for row in rows) or time.monotonic() >= deadline:
            raise RuntimeError("; ".join(errors))
        time.sleep(3)


if __name__ == "__main__":
    raise SystemExit(main())
