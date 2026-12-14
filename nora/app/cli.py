"""Run operator commands without starting the daemon or requiring model credentials. Record lookups
use read-only database transactions and allowlisted directory calls. Without signal-cli, groups
cannot resolve but pending people can still be listed without display names."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from nora.app import config_cli, lessons_cli, report
from nora.app.assess_run import AssessDisabledError
from nora.app.assess_run import render as assess_render
from nora.app.assess_run import run_nightly as assess_run_nightly
from nora.app.participation_measures import gather as gather_measures
from nora.app.participation_measures import measure as compute_measures
from nora.app.pending import correlate
from nora.app.place_backfill import backfill_places
from nora.app.place_backfill import render as render_place_backfill
from nora.config import Config, ConfigError, load
from nora.domain.models import UnattributedRow
from nora.domain.participation_measures import Refusal
from nora.domain.ports import ChannelDirectory
from nora.infra.life360 import Life360Client, Life360DiscoveryError
from nora.infra.sql import (
    SqlRecordStore,
    create_readonly_sql_engine,
    create_sql_engine,
    snapshot_at,
)
from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore
from nora.infra.sql.tension import SqlTensionStore
from nora.persons import Persons, PersonsError, load_persons
from nora.platform.discord import directory as discord_directory
from nora.platform.discord.channels import (
    _ROOM_CHANNEL_TYPES,
    StaticChannelDirectory,
)
from nora.platform.signal import directory
from nora.policy import Policy, PolicyError, load_policy

# Deliberately larger than `nora.app.adoption.DEFAULT_SCAN_LIMIT`: adoption is a
# recurring chore competing for SQLite's single writer, while this is one
# operator-initiated read that should cover the whole retained backlog.
DEFAULT_SCAN_LIMIT = 5000


# Seven days matches Prometheus retention for participation comparisons.
DEFAULT_MEASURE_DAYS = 7


class CliError(Exception):
    """An operator-diagnosable failure. `main` prints it and exits 1 — this
    module never lets a stack trace reach the terminal, because a traceback at
    3am is a second problem, not a diagnosis."""


def add_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    """Register commands on the daemon parser while preserving its global configuration option."""
    groups = subparsers.add_parser(
        "groups", parents=[parent],
        help="every group signal-cli knows, with its id and policy verdict",
    )
    groups.set_defaults(func=cmd_groups)

    persons = subparsers.add_parser(
        "persons", parents=[parent], help="identity mapping helpers",
    )
    persons_sub = persons.add_subparsers(dest="persons_command", required=True)
    pending = persons_sub.add_parser(
        "pending", parents=[parent],
        help="senders in the audit DB that map to nobody, with a paste-ready stanza",
    )
    pending.add_argument(
        "--limit", type=int, default=DEFAULT_SCAN_LIMIT,
        help=f"unattributed audit rows to scan (default {DEFAULT_SCAN_LIMIT})",
    )
    pending.set_defaults(func=cmd_pending)

    # Participation measures are read-only and never invoke a model.
    measure = subparsers.add_parser(
        "measure", parents=[parent],
        help="measures the rooms produce for free — no model, no behaviour change",
    )
    measure_sub = measure.add_subparsers(dest="measure_command", required=True)
    measure_participation = measure_sub.add_parser(
        "participation", parents=[parent],
        help="expiry-without-action, HOLDING refusal, override, ignored",
    )
    measure_participation.add_argument(
        "--days", type=int, default=DEFAULT_MEASURE_DAYS,
        help=f"how far back to read rows (default {DEFAULT_MEASURE_DAYS})",
    )
    measure_participation.add_argument(
        "--refusals", type=Path, default=None,
        help="Historical refusal JSON; without it the two "
             "refusal-side measures report nothing considered",
    )
    measure_participation.set_defaults(func=cmd_measure_participation)

    # Only the snapshot destination may be written. Keep the source engine read-only.
    snap = subparsers.add_parser(
        "snapshot", parents=[parent],
        help="every store as of T, plus the doctrine/config/deploy in force, "
             "into an empty sandbox database (dry run without --into)",
    )
    snap.add_argument(
        "--at", required=True,
        help="the instant, ISO-8601 with an offset (2026-09-27T14:00:00+08:00) "
             "or epoch milliseconds",
    )
    snap.add_argument(
        "--source", default=None,
        help="database to read (default: the URL in the config's database env var); "
             "on the deploy host this is the eval clone, nora_eval",
    )
    snap.add_argument(
        "--into", default=None,
        help="an EMPTY migrated database to seed (e.g. `createdb -T nora_eval_blank X`); "
             "omitted, the command is a dry run",
    )
    snap.add_argument(
        "--files-out", type=Path, default=None,
        help="also write the doctrine, Dreamer corpus and config files in force at T here",
    )
    snap.add_argument(
        "--dry-run", action="store_true",
        help="report what would be copied and what was in force; write nothing",
    )
    snap.set_defaults(func=cmd_snapshot)

    lessons = subparsers.add_parser(
        "lessons", parents=[parent], help="Nora's lessons per unit (operator only)",
    )
    lessons_sub = lessons.add_subparsers(dest="lessons_command", required=True)
    lessons_list = lessons_sub.add_parser(
        "list", parents=[parent], help="a unit's lessons, active ones unless --all",
    )
    lessons_list.add_argument("--unit", required=True, help="the unit")
    lessons_list.add_argument(
        "--all", action="store_true", help="include retired lessons",
    )
    lessons_list.set_defaults(func=cmd_lessons_list)
    lessons_show = lessons_sub.add_parser(
        "show", parents=[parent], help="one graph lesson by id, live or retired",
    )
    lessons_show.add_argument("lesson_id")
    lessons_show.set_defaults(func=cmd_lessons_show)
    lessons_retire = lessons_sub.add_parser(
        "retire", parents=[parent],
        help="retire a lesson as the operator; it is not learned again from "
             "outcomes no newer than now (a dry run unless --apply)",
    )
    lessons_retire.add_argument("lesson_id")
    lessons_retire.add_argument("--why", required=True, help="reason shown in the command result")
    lessons_retire.add_argument("--apply", action="store_true", help="write")
    lessons_retire.set_defaults(func=cmd_lessons_retire)
    # The lessons the doctrine check refused, with the law each pulled
    # against. Operator-only by design.
    lessons_tensions = lessons_sub.add_parser(
        "tensions", parents=[parent],
        help="lessons refused for loosening a law rule, newest first",
    )
    lessons_tensions.add_argument("--unit", help="one unit (default: all)")
    lessons_tensions.add_argument("--limit", type=int, default=20)
    lessons_tensions.set_defaults(func=cmd_lessons_tensions)

    presence = subparsers.add_parser(
        "presence", parents=[parent], help="Life360 presence helpers",
    )
    presence_sub = presence.add_subparsers(dest="presence_command", required=True)
    members = presence_sub.add_parser(
        "members", parents=[parent],
        help="list your Life360 circles + members (id + name) to paste into identity.toml",
    )
    members.set_defaults(func=cmd_presence_members)

    memory = subparsers.add_parser(
        "memory", parents=[parent],
        help="memory maintenance (operator only)",
    )
    memory_sub = memory.add_subparsers(dest="memory_command", required=True)
    places = memory_sub.add_parser(
        "backfill-places", parents=[parent],
        help="give cached geocodes their "
             "district and city (a dry run unless --apply); idempotent",
    )
    places.add_argument(
        "--apply", action="store_true",
        help="ask the geocoder and write; without it nothing is asked or changed",
    )
    places.add_argument(
        "--per-second", type=float, default=2.0,
        help="at most this many lookups a second (each is one call per language)",
    )
    places.add_argument(
        "--limit", type=int, default=10_000, help="at most this many rows per list",
    )
    places.set_defaults(func=cmd_memory_backfill_places)

    # Recording nightly checks requires a writable engine.
    assess = subparsers.add_parser(
        "assess", parents=[parent], help="the Assess adaptor's reports (operator only)",
    )
    assess_sub = assess.add_subparsers(dest="assess_command", required=True)
    run_nightly = assess_sub.add_parser(
        "run-nightly", parents=[parent],
        help="run every nightly data-quality check and print the report "
             "(written to assess_report unless --no-record)",
    )
    run_nightly.add_argument(
        "--no-record", action="store_true",
        help="print the report without writing it",
    )
    run_nightly.set_defaults(func=cmd_assess_run_nightly)

    # `config` — the operator's safe config mutation surface (deploy
    # convention §4.5). See config_cli.py for the atomic-write and
    # double-validation guarantees.
    config_cli.add_config_subcommands(subparsers, parent)

    # OAuth bootstrap writers; current chains remain in state/.
    xai_login = subparsers.add_parser(
        "xai-login", parents=[parent],
        help="xAI OAuth device flow — get XAI_OAUTH_REFRESH_TOKEN for image generation",
    )
    xai_login.add_argument(
        "--env-file", default=None,
        help="legacy .env bootstrap output (default: secret.toml beside config)",
    )
    xai_login.set_defaults(func=cmd_xai_login)

    codex_login = subparsers.add_parser(
        "openai-codex-login", parents=[parent],
        help="OpenAI device login — get OPENAI_CODEX_REFRESH_TOKEN for image generation",
    )
    codex_login.add_argument(
        "--env-file", default=None,
        help="legacy .env bootstrap output (default: secret.toml beside config)",
    )
    codex_login.add_argument(
        "--from-codex-auth", default="",
        help="import from a dedicated `CODEX_HOME=<dir> codex login`'s auth.json "
             "instead of running the device flow (never ~/.codex/auth.json)",
    )
    codex_login.set_defaults(func=cmd_openai_codex_login)


def run(args: argparse.Namespace) -> int:
    """Execute the selected subcommand. Returns a process exit code."""
    return asyncio.run(execute(args))


async def execute(args: argparse.Namespace) -> int:
    """Map CLI errors to messages and exit codes outside the event loop runner."""
    try:
        return int(await args.func(args))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _config(args: argparse.Namespace) -> Config:
    try:
        return load(Path(args.config), require_secrets=False)
    except ConfigError as exc:
        raise CliError(str(exc)) from exc


def _policy(cfg: Config) -> Policy:
    try:
        return load_policy(cfg.policy_file)
    except PolicyError as exc:
        raise CliError(f"policy error: {exc}") from exc


def _persons(cfg: Config) -> Persons:
    try:
        return load_persons(cfg.identity_file)
    except PersonsError as exc:
        raise CliError(f"person mapping error: {exc}") from exc


def _bootstrap_path(args: argparse.Namespace) -> Path:
    if args.env_file:
        return Path(args.env_file)
    return Path(args.config).resolve().parent / "secret.toml"


def _write_bootstrap(path: Path, marker: str, token: str) -> None:
    if path.suffix == ".toml":
        from nora.secret import write
        write(path, marker.removesuffix("="), token)
    else:
        _rewrite_env(path, marker, token)


def _rewrite_env(env_path: Path, marker: str, refresh_token: str) -> None:
    """Legacy explicit env output; atomic private replacement."""
    import tempfile
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    kept = [line for line in lines if not line.startswith(marker)]
    kept.append(f"{marker}{refresh_token}")
    fd, temporary = tempfile.mkstemp(prefix=".bootstrap-", dir=env_path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write("\n".join(kept) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, env_path)
    finally:
        Path(temporary).unlink(missing_ok=True)


async def cmd_xai_login(args: argparse.Namespace) -> int:
    """Write a new bootstrap; rotating state stays in state/."""
    from nora.infra.image_gen.xai_oauth import (
        XaiOAuthFlowError,
        device_flow_login,
    )
    try:
        refresh_token = await device_flow_login()
    except XaiOAuthFlowError as exc:
        raise CliError(str(exc)) from exc

    env_path = _bootstrap_path(args)
    marker = "XAI_OAUTH_REFRESH_TOKEN="
    await asyncio.to_thread(_write_bootstrap, env_path, marker, refresh_token)

    print(f"ok — refresh token written to {env_path}")
    if not args.env_file:
        print("Remove legacy XAI_OAUTH_REFRESH_TOKEN overrides before recreation.")
    print("Recreate affected readers through the installed deployment path; "
          "see the configuration guide. Access tokens refresh automatically.")
    return 0


async def cmd_openai_codex_login(args: argparse.Namespace) -> int:
    """Write a fresh Codex bootstrap without changing current state."""
    from nora.infra.image_gen.openai_codex_oauth import (
        CodexLoginError,
        device_flow_login,
        refresh_token_from_codex_auth,
    )
    try:
        if args.from_codex_auth:
            refresh_token = refresh_token_from_codex_auth(Path(args.from_codex_auth))
        else:
            refresh_token = (await device_flow_login()).refresh_token
    except CodexLoginError as exc:
        raise CliError(str(exc)) from exc

    env_path = _bootstrap_path(args)
    await asyncio.to_thread(
        _write_bootstrap, env_path, "OPENAI_CODEX_REFRESH_TOKEN=", refresh_token,
    )
    print(f"ok — bootstrap refresh token written to {env_path}")
    if not args.env_file:
        print("Remove legacy OPENAI_CODEX_REFRESH_TOKEN overrides before recreation.")
    if args.from_codex_auth:
        print(f"delete {args.from_codex_auth} and its CODEX_HOME now: a codex CLI "
              "that refreshes from it logs Nora out.")
    print("Recreate affected readers through the installed deployment path; "
          "see the configuration guide. Current tokens remain in "
          "./state/openai-codex-oauth.json.")
    return 0


async def cmd_groups(args: argparse.Namespace) -> int:
    cfg = _config(args)
    signal = cfg.platforms.signal
    policy = _policy(cfg)
    try:
        groups = await directory.list_groups(
            base_url=signal.base_url, account=signal.account,
        )
    except directory.DirectoryError as exc:
        raise CliError(
            f"{exc}\n"
            "`nora groups` has to ask the daemon which groups exist — there is "
            "nowhere else that knows. Check it with:\n"
            "    docker compose ps signal-cli\n"
            f"    curl -sI {signal.base_url.rstrip('/')}/api/v1/check"
        ) from exc

    for line in report.render_groups(
        groups=groups, policy=policy,
        policy_path=str(cfg.policy_file), base_url=signal.base_url,
    ):
        print(line)

    # Reload policy against these same REST results so channel modes reflect live guild expansion.
    discord_cfg = cfg.platforms.discord
    if discord_cfg.enabled:
        token = cfg.credentials.get(discord_cfg.token_env, "")
        guild_entries = [c for c in policy.conversations if c.guild]
        error = ""
        guilds: list[discord_directory.DiscordGuild] = []
        by_guild: dict[str, list[discord_directory.DiscordChannel]] = {}
        if not token:
            error = f"{discord_cfg.token_env} is unset"
        else:
            try:
                guilds = await discord_directory.list_guilds(token=token)
                for entry in guild_entries:
                    raw = await discord_directory.list_channels(
                        token=token, guild_id=entry.guild,
                    )
                    by_guild[entry.guild] = raw
            except discord_directory.DirectoryError as exc:
                error = str(exc)
            channels_dir = StaticChannelDirectory(
                {
                    entry.guild: {
                        ch.id: ch.name for ch in by_guild.get(entry.guild, [])
                        if ch.type in _ROOM_CHANNEL_TYPES and not ch.parent_id
                    }
                    for entry in guild_entries
                },
                threads={
                    ch.id: ch.parent_id
                    for raw in by_guild.values() for ch in raw
                    if ch.parent_id
                },
            )
            policy = _policy_with(cfg, channels_dir)
        for line in report.render_discord_guilds(
            guilds=guilds, channels=by_guild, policy=policy, error=error,
        ):
            print(line)
    return 0


def _policy_with(cfg: Config, channels: ChannelDirectory) -> Policy:
    try:
        return load_policy(cfg.policy_file, channels=channels)
    except PolicyError as exc:
        raise CliError(f"policy error: {exc}") from exc


async def cmd_presence_members(args: argparse.Namespace) -> int:
    """List Life360 circles and member IDs from one authenticated read."""
    cfg = _config(args)
    presence = cfg.presence
    creds = {
        presence.client_credential_env: cfg.credentials.get(presence.client_credential_env, ""),
        presence.username_env: cfg.credentials.get(presence.username_env, ""),
        presence.password_env: cfg.credentials.get(presence.password_env, ""),
    }
    access_token = cfg.credentials.get(presence.auth_token_env, "")
    missing = [name for name, value in creds.items() if not value and not access_token]
    if missing:
        raise CliError(
            "these Life360 env vars are unset: " + ", ".join(missing) + "\n"
            "Add them to secret.toml or the explicit environment. "
            f"{presence.client_credential_env} is the Life360 "
            "app's Basic credential (a public app constant, the same for every "
            f"unofficial client); {presence.username_env}/{presence.password_env} "
            f"are your Life360 login — or set {presence.auth_token_env} if "
            "Life360 refuses the password login."
        )
    client = Life360Client(
        client_credential=creds[presence.client_credential_env],
        username=creds[presence.username_env],
        password=creds[presence.password_env],
        access_token=access_token or None,
    )
    try:
        circles = await client.discover()
    except Life360DiscoveryError as exc:
        raise CliError(f"life360 discovery failed: {exc}") from exc
    for line in report.render_presence_members(circles):
        print(line)
    return 0


def _profile_tracing(cfg: Config) -> None:
    """Use the daemon's existing trace destination for explicitly requested model work."""
    if cfg.obs.tracing.enabled:
        from nora.agent.telemetry import setup_agent_tracing
        from nora.infra.version import VersionManifest
        from nora.obs.tracing import build_sampler
        entry = VersionManifest().current().entry
        setup_agent_tracing(sampler=build_sampler(), service_name="nora",
            exporter=cfg.obs.tracing.exporter, endpoint=cfg.obs.tracing.endpoint,
            headers_env=cfg.obs.tracing.headers_env, credentials=cfg.credentials,
            service_version=entry.version if entry is not None else "",
            environment=cfg.obs.errors.environment)








async def cmd_memory_backfill_places(args: argparse.Namespace) -> int:
    """Backfill places with a writable engine for applied changes."""
    from nora.app.composition_readers import reverse_geocoder
    from nora.infra.geocode import CachingBilingualGeocoder

    cfg = _config(args)
    found = reverse_geocoder(cfg, cfg.credentials, cache_store=None)
    geocoder = found if isinstance(found, CachingBilingualGeocoder) else None
    engine = create_sql_engine(_database_url(cfg))
    try:
        result = await backfill_places(
            cache=SqlGeocodeCacheStore(engine), geocoder=geocoder,
            content_checks=cfg.content_checks.enabled,
            apply=bool(args.apply), per_second=float(args.per_second), limit=int(args.limit),
        )
    finally:
        await engine.dispose()
    for line in render_place_backfill(result):
        print(line)
    return 1 if result.geocodes.failed else 0






async def cmd_lessons_list(args: argparse.Namespace) -> int:
    return await lessons_cli.list_lessons(
        _database_url(_config(args)), args.unit, everything=bool(args.all),
    )


async def cmd_lessons_tensions(args: argparse.Namespace) -> int:
    """`nora lessons tensions [--unit U] [--limit N]`, READ ONLY."""
    engine = create_readonly_sql_engine(_database_url(_config(args)))
    try:
        found = await SqlTensionStore(engine).recent(unit=args.unit, limit=args.limit)
    finally:
        await engine.dispose()
    for line in lessons_cli.render_tensions(found):
        print(line)
    return 0


async def cmd_lessons_show(args: argparse.Namespace) -> int:
    """`nora lessons show ID`, READ ONLY: one graph lesson."""
    cfg = _config(args)
    try:
        return await lessons_cli.show_lesson(
            _database_url(cfg), _policy(cfg), args.lesson_id,
        )
    except lessons_cli.GraphLessonError as exc:
        raise CliError(str(exc)) from exc


async def cmd_lessons_retire(args: argparse.Namespace) -> int:
    cfg = _config(args)
    try:
        return await lessons_cli.retire_lesson(
            _database_url(cfg), _policy(cfg), args.lesson_id, apply=args.apply, why=args.why,
        )
    except lessons_cli.GraphLessonError as exc:
        raise CliError(str(exc)) from exc


async def cmd_assess_run_nightly(args: argparse.Namespace) -> int:
    """Report disabled assessment as a CLI error instead of a traceback. Exit nonzero when any
    check fails or errors, so a raised check never reads as a quiet night."""
    cfg = _config(args)
    engine = create_sql_engine(_database_url(cfg))
    try:
        try:
            outcome = await assess_run_nightly(
                engine, mode=cfg.assess.mode, record=not args.no_record,
            )
        except AssessDisabledError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    finally:
        await engine.dispose()
    for line in assess_render(outcome.report):
        print(line)
    return 1 if outcome.report.failing_checks or outcome.report.errored_checks else 0




async def cmd_measure_participation(args: argparse.Namespace) -> int:
    """Calculate participation measures from recorded data without changing it or invoking
    models."""
    cfg = _config(args)
    days = int(args.days)
    if days <= 0:
        raise CliError(f"--days must be positive; got {days}")
    now = datetime.now(UTC)
    # Use epoch milliseconds throughout because seconds would shift bounds away from the recorded
    # messages and decisions.
    now_ms = int(now.timestamp() * 1000)
    since = now_ms - days * 86_400_000

    refusals: tuple[Refusal, ...] = ()
    refusal_source = "not supplied — the two refusal-side measures did not run"
    if args.refusals is not None:
        refusals, refusal_source = _load_refusals(args.refusals, since=since)

    url = _database_url(cfg)
    try:
        rows = await gather_measures(url, since=since)
    except Exception as exc:  # one readable line, never a traceback
        raise CliError(
            f"could not read the rows in {_redacted(url)}: "
            f"{type(exc).__name__}: {exc}. Is nora-db up, and has Nora run "
            "against this config yet?"
        ) from exc

    for line in report.render_measures(
        compute_measures(rows, refusals, now=now_ms),
        source=_redacted(url),
        window=f"last {days}d",
        refusals=len(refusals),
        refusal_source=refusal_source,
    ):
        print(line)
    return 0


def _load_refusals(path: Path, *, since: int) -> tuple[tuple[Refusal, ...], str]:
    """Refuse short coverage in epoch milliseconds because missing refusals look clean."""
    try:
        payload = json.loads(path.read_text())
        rows = tuple(
            Refusal(
                conversation_id=str(r["conversation_id"]),
                at=int(r["at"]),
                provenance=r.get("provenance", "counter"),
            )
            for r in payload["refusals"]
        )
        covers_from = int(payload["covers_from"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CliError(
            f"could not read refusals from {path}: {type(exc).__name__}: {exc}"
        ) from exc
    if covers_from > since:
        raise CliError(
            f"{path} only covers from {datetime.fromtimestamp(covers_from / 1000, UTC)}, "
            f"but --days asks for {datetime.fromtimestamp(since / 1000, UTC)}. A short "
            "refusal list makes both refusal-side measures look clean, which is "
            "what they would also say if nothing had been refused. Lower --days."
        )
    provenance = {r.provenance for r in rows} or {"counter"}
    return rows, "/".join(sorted(provenance))


async def cmd_pending(args: argparse.Namespace) -> int:
    cfg = _config(args)
    signal = cfg.platforms.signal
    persons = _persons(cfg)
    limit = int(args.limit)
    if limit <= 0:
        # `RecordStore.unattributed` returns `[]` for a non-positive limit, and
        # the report would then say "no unattributed rows at all" — a false
        # statement about the database produced by a typo in a flag.
        raise CliError(f"--limit must be positive; got {limit}")
    url = _database_url(cfg)
    contacts, groups, note = await _directory(base_url=signal.base_url,
                                              account=signal.account)
    rows = await _unattributed(url, limit=limit)
    accounts = correlate(rows=rows, persons=persons, contacts=contacts, groups=groups)

    for line in report.render_pending(
        accounts=accounts,
        identity_path=str(cfg.identity_file),
        source=_redacted(url),
        scanned=len(rows),
        truncated=len(rows) >= limit,
        daemon_note=note,
        daemon_ok=not note,
    ):
        print(line)
    return 0


async def _directory(
    *, base_url: str, account: str
) -> tuple[list[directory.SignalContact], list[directory.SignalGroup], str]:
    """Return empty rosters with an outage note so pending identities remain inspectable."""
    try:
        contacts = await directory.list_contacts(base_url=base_url, account=account)
        groups = await directory.list_groups(base_url=base_url, account=account)
    except directory.DirectoryError as exc:
        return [], [], (
            f"WARNING: signal-cli is unreachable ({exc}).\n"
            "Names below read 'unknown' and two ids of one account are merged "
            "only when they arrived on the same message — so one person may "
            "appear twice. Re-run once the daemon is back before pasting."
        )
    return contacts, groups, ""


#: The earliest epoch-ms `--at` accepts, 2020-01-01T00:00:00Z. Nora's record
#: starts years after it; a smaller number is a date typed without dashes
#: (`20260927` is 1970 in milliseconds) and is refused, never read as 1970.
EPOCH_MS_FLOOR = 1_577_836_800_000


def parse_instant(text: str) -> datetime:
    """`--at`: epoch milliseconds (from 2020 on), or ISO-8601 WITH an offset.
    A naive time is refused: system time is an instant, and guessing the zone
    would move the snapshot by hours without saying so."""
    raw = text.strip()
    if raw.isdigit():
        if int(raw) < EPOCH_MS_FLOOR:
            raise CliError(
                f"--at {text!r} is before 2020 as epoch milliseconds; give "
                "ISO-8601 with an offset (2026-09-27T14:00:00+08:00)"
            )
        return datetime.fromtimestamp(int(raw) / 1000, tz=UTC)
    try:
        at = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise CliError(f"--at {text!r} is neither epoch ms nor ISO-8601") from exc
    if at.tzinfo is None:
        raise CliError(f"--at {text!r} has no offset; give one (e.g. +08:00 or Z)")
    return at


async def cmd_snapshot(args: argparse.Namespace) -> int:
    """Plan a historical snapshot and optionally seed it into an empty, migrated database."""
    at = parse_instant(str(args.at))
    source_url = args.source or _database_url(_config(args))
    dry = bool(args.dry_run) or (args.into is None and args.files_out is None)
    source = create_readonly_sql_engine(source_url)
    try:
        try:
            shot = await snapshot_at.plan(source, at)
        except snapshot_at.SnapshotRefusedError as exc:
            raise CliError(str(exc)) from exc
        for line in snapshot_at.render_plan(shot, source=_redacted(source_url), dry_run=dry):
            print(line)
        forced = shot.in_force
        unavailable = forced.missing()
        if unavailable:
            print(
                "in force at T but unrecorded (a restore composes these from "
                "today's files or not at all): " + ", ".join(unavailable)
            )
        if dry:
            return 0
        if args.files_out is not None:
            _forced, written = await snapshot_at.materialise(source, at, Path(args.files_out))
            print(f"wrote {len(written)} files under {args.files_out}")
        if args.into is not None:
            target = create_sql_engine(str(args.into))
            try:
                seeded = await snapshot_at.seed(source, target, at)
            except snapshot_at.SnapshotRefusedError as exc:
                raise CliError(str(exc)) from exc
            finally:
                await target.dispose()
            print(
                f"seeded {_redacted(str(args.into))}: {sum(seeded.copied.values())} rows "
                f"in {len(seeded.copied)} tables, {seeded.history_rows} history rows"
            )
            print(f"  replay readiness {seeded.replay_readiness}")
            for table, count in sorted(seeded.orphaned.items()):
                print(f"  not copied: {count} {table} rows whose parent was not held at T")
    finally:
        await source.dispose()
    return 0


def _database_url(cfg: Config) -> str:
    """Report a missing database environment setting as a command error."""
    url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not url:
        raise CliError(
            f"environment variable {cfg.store.database_url_env} is not set — it "
            "must hold the PostgreSQL URL of the record store. After cutover this "
            "command runs via `docker exec` into a nora-network container, where "
            "the container already carries it (DEC-51)."
        )
    return url


def _redacted(url: str) -> str:
    """Exclude passwords because this connection label appears in reports."""
    try:
        u = make_url(url)
    except ArgumentError:
        return "the PostgreSQL record store"
    where = "/".join(filter(None, [f"{u.host or ''}:{u.port}" if u.host else "", u.database]))
    return f"{u.username}@{where}" if u.username else where or "the PostgreSQL record store"


def readonly_store(url: str) -> SqlRecordStore:
    """Open a read-only store for operator queries."""
    return SqlRecordStore(create_readonly_sql_engine(url))


async def _unattributed(url: str, *, limit: int) -> list[UnattributedRow]:
    """Skip migrations because even schema maintenance would write to the source."""
    store = readonly_store(url)
    try:
        return await store.unattributed(limit=limit)
    except Exception as exc:  # one readable line, never a traceback
        raise CliError(
            f"could not read the record store at {_redacted(url)}: "
            f"{type(exc).__name__}: {exc}. Is nora-db up, and has Nora run "
            "against this config yet?"
        ) from exc
    finally:
        await store.aclose()
