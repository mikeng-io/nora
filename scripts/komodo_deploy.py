"""Komodo Compose command wrapper; install beside verify-deploy.py on the host.

Komodo owns Git, scheduling and change detection. This wraps only config/up.
No host secret is printed by config; up succeeds only after independent readback.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

REGISTRY = 'ghcr.io/mikeng-io/nora-'
COHORT = {
    'http-egress': 'http-egress',
    'nora': 'nora', 'presence': 'nora', 'analytics': 'nora',
    'stt': 'stt', 'voice-wake': 'voice-wake',
    'voice-sidecar': 'voice-sidecar', 'signal-bridge': 'signal-bridge',
    'discord-bridge': 'discord-bridge',
    'whatsapp-bridge': 'whatsapp-bridge', 'instagram-bridge': 'instagram-bridge',
    'bridge-projection': 'bridge-projection',
}
# Services of earlier releases: accepted for rollback, never applied, and their containers removed.
RETIRED = {'site': 'site', 'app': 'app'}
ORY_EXTENSION = 'x-nora-ory'
ORY_LABEL = 'io.nora.release.ory=true'
ORY_CONSUMERS = ('nora', 'presence', 'analytics')
ORY_MIGRATIONS = ('kratos-migrate', 'keto-migrate')
ORY_SERVERS = ('kratos', 'keto')
ORY_SERVICES = ('ory-provision', *ORY_MIGRATIONS, *ORY_SERVERS)
ISSUER_EXTENSION = 'x-nora-issuer'
ISSUER_LABEL = 'io.nora.release.issuer=true'
ISSUER_SERVICES = ('hydra-provision', 'hydra-migrate', 'hydra')
PORTAL_EXTENSION = 'x-nora-portal'
PORTAL_LABEL = 'io.nora.release.portal=true'
PORTAL_SERVICES = ('public-door', 'portal', 'portal-relay')
PORTAL_ISSUER_EXTENSION = 'x-nora-portal-issuer'  # added while both are installed
PORTAL_ISSUER = 'portal-issuer'
ISSUER_HOST_EXTENSION = 'x-nora-issuer-host'  # the release's file server can keep it apart
# `[social.<section>]`: its part, extension and service, the module whose `build_bridge` refuses a
# missing credential, and the settings that name a variable, with the service's own name for it.
SOCIAL_PARTS = {
    'actions': ('social-write', 'x-nora-social-write', 'social-write',
                'nora.infra.social.write_bridge_server',
                {'auth_token_env': 'NORA_SOCIAL_WRITE_TOKEN',
                 'signing_secret_env': 'NORA_SOCIAL_ACTION_SECRET'}),
    'accounts': ('accounts', 'x-nora-accounts', 'social-bridge', 'nora.infra.social.__main__', {}),
}
LIVE_CALL_EXTENSION = 'x-nora-live-call'
# Each service whose settings and credentials the candidate image itself checks, where it runs.
# FILE_ALONE becomes the argument that leaves the database out, on a host that keeps settings there:
# a check has no network. Any other host's release may be older than the argument.
CANDIDATE_CHECKS = (
    ('nora', 'from nora.config import load; load(Path("/tmp/config.toml")FILE_ALONE)',
     'credential-validation'),
    ('public-door', 'from nora.app.public_door_process import public_door_process; '
     'public_door_process(Path("/tmp/config.toml")FILE_ALONE)', 'public-door-validation'),
    ('call-host', 'from nora.app.call_host_process import CallHostProcess; from nora.config '
     'import load; CallHostProcess(load(Path("/tmp/config.toml"), require_secrets=False'
     'FILE_ALONE), '
     'host="127.0.0.1", port=0)', 'call-host-validation'),
)
PG_SSL_MODES = {'disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'}


class CommandError(RuntimeError):
    """Only safe metadata may cross the Komodo output boundary."""

    def __init__(self, stage: str, returncode: int, diagnostic: Path | None):
        self.returncode = returncode
        detail = (f'private diagnostic: {diagnostic}' if diagnostic
                  else 'private diagnostic unavailable')
        super().__init__(f'{stage} failed (exit {returncode}); {detail}')


def run(command: list[str], *, stage: str, output: bool = False,
        env: dict[str, str] | None = None) -> str:
    # Capture subprocess output: Compose config and validation errors can quote secrets.
    result = subprocess.run(  # noqa: S603 -- validated Compose argv, no shell
        command, stdin=subprocess.DEVNULL, capture_output=True, check=False,
        env=None if env is None else {**os.environ, **env})
    if result.returncode:
        diagnostic = None
        try:
            # mkstemp semantics: exclusive creation, mode 0600 even with a permissive umask.
            with tempfile.NamedTemporaryFile(prefix='failure-', suffix='.log',
                                             dir=Path(__file__).parent, delete=False) as private:
                private.write(b'stdout:\n' + result.stdout + b'\nstderr:\n' + result.stderr)
                diagnostic = Path(private.name)
        except OSError:
            # Recording failure must neither leak its exception nor hide the command's exit.
            diagnostic = None
        raise CommandError(stage, result.returncode, diagnostic) from None
    return result.stdout.decode(errors='replace') if output else ''


def compose_prefix(command: list[str]) -> tuple[list[str], str]:
    if command[:2] != ['docker', 'compose']:
        raise ValueError('expected native docker compose command')
    for index, token in enumerate(command[2:], 2):
        if token in ('config', 'up'):
            return command[:index], token
    raise ValueError('only config/up may use this wrapper')


def expected_images(manifest: dict) -> dict[str, str]:
    number = r'(?:0|[1-9][0-9]*)'
    version = re.fullmatch(rf'v{number}\.{number}\.{number}(?:-[1-9][0-9]*-g([0-9a-f]{{7,40}}))?',
                           manifest['version'])
    channel = manifest.get('channel', 'release')  # existing stable manifests remain valid
    if version is None or channel not in ('release', 'master'):
        raise ValueError('invalid deployment version or channel')
    if not re.fullmatch(r'[0-9a-f]{40}', manifest['commit']):
        raise ValueError('invalid source commit')
    if version[1] and (channel != 'master' or not manifest['commit'].startswith(version[1])):
        raise ValueError('snapshot stamp differs from master source')
    images = manifest['services']
    owned = set(images) - set(RETIRED)
    if owned not in (set(COHORT), set(COHORT) - {'http-egress'}):
        raise ValueError('release service set differs from installed ownership')
    for service, image in images.items():
        pattern = re.escape(REGISTRY + {**COHORT, **RETIRED}[service]) + r'@sha256:[0-9a-f]{64}'
        if not re.fullmatch(pattern, image):
            raise ValueError(f'invalid pinned image for {service}')
    if len({images[s] for s in ('nora', 'presence', 'analytics')}) != 1:
        raise ValueError('shared Nora services must use one image')
    return {s: image for s, image in images.items() if s not in RETIRED}


def reload_services(resolved: dict, images: dict, request: Path) -> list[str]:
    """Only an explicit host-local request forces loaded-once file readers."""
    if not request.exists():
        return []
    value = json.loads(request.read_text())
    if not isinstance(value, dict):
        raise ValueError('invalid scoped config reload request')
    files = value['files']
    if (set(value) != {'files'} or not isinstance(files, list) or not files
            or not all(isinstance(f, str) for f in files)
            or not set(files) <= {
                'config.toml', 'identity.toml', 'policy.toml', 'secret.toml', '.env'}):
        raise ValueError('invalid scoped config reload request')
    if set(files) & {'secret.toml', '.env'}:
        return [name for name in images if name not in {
            'stt', 'signal-bridge', 'discord-bridge', 'http-egress', 'portal', 'portal-relay',
            PORTAL_ISSUER}]
    targets = {'/app/' + f for f in files}
    # stt loads 3 GB: only its own settings remake it, through stt_overlay's label.
    readers = [name for name in images if name != 'stt' and any(
        v['target'] in targets for v in resolved['services'][name].get('volumes', []))]
    if not readers:
        raise ValueError('reload request has no owned file readers')
    return readers


def reconcile_services(prefix: list[str], images: dict, reload: list[str]) -> None:
    options = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never']
    # Native Compose hashes image + effective service config. Never force the
    # normal cohort: unchanged containers must retain their identity.
    run([*prefix, *options, *images], stage='recreate')
    if reload:
        run([*prefix, *options, '--force-recreate', *reload], stage='config-reload')


def stt_overlay(config: Path, directory: Path,
                render: Path = Path('/dev/dri/renderD128')) -> list[str]:
    """Label stt with a digest of the only section it reads, so that Compose remakes
    it when that changes; grant only a selected Vulkan backend its render node."""
    speech = tomllib.loads(config.read_text()).get('speech', {})
    digest = hashlib.sha256(json.dumps(speech, sort_keys=True, default=str).encode())
    service: dict = {'labels': {'io.nora.speech-config': digest.hexdigest()[:16]}}
    stt, wake = speech.get('stt', {}), speech.get('wake', {})
    if (stt.get('qwen', {}).get('device', 'cpu') == 'vulkan'
            and 'qwen3-asr-hk-0.6b' in (stt.get('model'), wake.get('stt_model'))):
        node = render.stat()
        if not stat.S_ISCHR(node.st_mode):
            raise ValueError('STT Vulkan render node is not a character device')
        service |= {'devices': [f'{render}:{render}:rw'], 'group_add': [str(node.st_gid)]}
    overlay = directory / 'stt.json'
    overlay.write_text(json.dumps({'services': {'stt': service}}))
    overlay.chmod(0o600)
    return ['-f', str(overlay)]


def deploy_ory_enabled(config: dict) -> bool:
    enabled = config.get('identity', {}).get('managed', {}).get('deploy_ory', False)
    if not isinstance(enabled, bool):
        raise ValueError('deploy_ory requires a TOML boolean')
    return enabled


class Issuer(NamedTuple):
    """Where the issuer is, where the portal is, and the issuer's host when that is its own."""

    url: str
    portal: str
    host: str | None = None

    def environment(self) -> dict[str, str]:
        """What Hydra is told: its own address, and the portal's pages it sends people to."""
        page = f'{self.portal}/sign-in/issuer/'
        return {'URLS_SELF_ISSUER': self.url, 'URLS_LOGIN': page + 'login',
                'URLS_CONSENT': page + 'consent', 'URLS_ERROR': page + 'error'}

    def routes(self) -> list[str]:
        """What the file server is told: which way to the issuer, and for which host."""
        if self.host is None:
            return ['NORA_ISSUER_ROUTES=/etc/caddy/issuer.caddy']
        return ['NORA_ISSUER_ROUTES=/etc/caddy/issuer-host.caddy', f'NORA_ISSUER_HOST={self.host}']


def installed_issuer(config: dict) -> Issuer | None:
    """The issuer this installation runs, or None where Nora asks none here."""
    admin = config.get('identity', {}).get('managed', {}).get('hydra_admin_url', '')
    if urlsplit(admin).hostname != 'hydra':
        return None
    public = config.get('api', {}).get('public', {})
    url = public.get('issuer_url') or public.get('url') or ''
    portal = public.get('portal_origin') or url.removesuffix('/')
    if (not re.fullmatch(r'https://[A-Za-z0-9.-]+(:[0-9]+)?/?', url)
            or not re.fullmatch(r'https://[A-Za-z0-9.-]+(:[0-9]+)?', portal)):
        raise ValueError('the issuer needs [api.public] url, an https origin')
    if url.removesuffix('/') == portal:
        return Issuer(url, portal)
    host = urlsplit(url).hostname
    if host in {urlsplit(portal).hostname, urlsplit(public.get('url', '')).hostname}:
        raise ValueError('an issuer away from portal_origin needs a host of its own')
    return Issuer(url, portal, host)


def validate_issuer_secrets(values: dict[str, str]) -> None:
    require_secrets(values, (
        ('ORY_HYDRA_DB_PASSWORD', r'[A-Za-z0-9_-]+'),
        ('ORY_HYDRA_SECRET_SYSTEM', r'[A-Za-z0-9_-]{32,}'),
        ('ORY_HYDRA_SECRET_COOKIE', r'[A-Za-z0-9_-]{32,}'),
        ('ORY_HYDRA_PAIRWISE_SALT', r'[A-Za-z0-9_-]{32,}'),
    ))
    if dsn := values.get('ORY_HYDRA_DSN', ''):
        validate_ory_dsn(dsn, 'hydra')


def require_secrets(values: dict[str, str], shapes: tuple[tuple[str, str], ...]) -> None:
    if any(not re.fullmatch(pattern, values.get(name, '')) for name, pattern in shapes):
        raise ValueError('missing or malformed Ory credential')


def validate_ory_secrets(values: dict[str, str]) -> None:
    require_secrets(values, (
        ('ORY_KRATOS_DB_PASSWORD', r'[A-Za-z0-9_-]+'),
        ('ORY_KETO_DB_PASSWORD', r'[A-Za-z0-9_-]+'),
        ('ORY_KRATOS_SECRET_DEFAULT', r'[A-Za-z0-9_-]{16,}'),
        ('ORY_KRATOS_SECRET_COOKIE', r'[A-Za-z0-9_-]{16,}'),
        ('ORY_KRATOS_SECRET_PAGINATION', r'[A-Za-z0-9_-]{16,}'),
        ('ORY_KRATOS_SECRET_CIPHER', r'[A-Za-z0-9_-]{32}'),
    ))
    for role in ORY_SERVERS:
        dsn = values.get(f'ORY_{role.upper()}_DSN', '')
        if dsn:
            validate_ory_dsn(dsn, role)


def validate_access_reader(values: dict[str, str], config: dict) -> None:
    """The bridges' access list reads the account bindings with it, under managed identity only.
    Its address is built from it in file mode too, so a malformed one is always refused."""
    password = values.get('NORA_ACCESS_READER_DB_PASSWORD', '')
    managed = config.get('identity', {}).get('backend') == 'managed'
    if (password or managed) and not re.fullmatch(r'[A-Za-z0-9_-]+', password):
        raise ValueError('missing or malformed NORA_ACCESS_READER_DB_PASSWORD')


def validate_ory_credentials(values: dict[str, str], config: dict,
                             issuer: Issuer | None) -> None:
    """All that an installation with Ory needs, and the issuer's where there is one."""
    validate_ory_secrets(values)
    validate_access_reader(values, config)
    if issuer:
        validate_issuer_secrets(values)


def validate_ory_dsn(dsn: str, role: str) -> None:
    try:
        parsed = urlsplit(dsn)
        port = parsed.port
    except ValueError:
        raise ValueError('malformed Ory DSN') from None
    sslmode = parse_qs(parsed.query, keep_blank_values=True).get('sslmode', [])
    if (parsed.scheme != 'postgres' or not parsed.hostname or port == 0
            or parsed.username != role or not parsed.password or parsed.path != f'/{role}'
            or parsed.fragment or any(ch.isspace() for ch in dsn)
            or len(sslmode) != 1 or sslmode[0] not in PG_SSL_MODES):
        raise ValueError('malformed Ory DSN')


def release_model(prefix: list[str], stage: str) -> dict:
    # Keep interpolation tokens intact until an overlay is added as a Compose file.
    return json.loads(run([*prefix, 'config', '--no-interpolate', '--no-env-resolution',
                           '--no-path-resolution', '--format', 'json'], stage=stage, output=True))


def overlay_file(overlay: dict, name: str, directory: Path) -> list[str]:
    with tempfile.NamedTemporaryFile(mode='w', prefix=f'{name}-', suffix='.json',
                                     dir=directory, delete=False) as private:
        json.dump(overlay, private)
    return ['-f', private.name]


def ory_overlay(prefix: list[str], directory: Path, issuer: Issuer | None = None) -> list[str]:
    """Ory's part of the release as Compose files, with the issuer's where there is one."""
    model = release_model(prefix, 'ory-release-config')
    options = overlay_file(model[ORY_EXTENSION], 'ory', directory)
    if issuer is None:
        return options
    if ISSUER_EXTENSION not in model:
        raise ValueError('this release carries no issuer')
    overlay = model[ISSUER_EXTENSION]
    overlay['services']['hydra']['environment'].update(issuer.environment())
    return [*options, *overlay_file(overlay, 'issuer', directory)]


def portal_settings(config: dict) -> dict:
    """`[api.public]` while it is enabled, else nothing."""
    door = config.get('api', {}).get('public', {})
    enabled = door.get('enabled', False)
    if not isinstance(enabled, bool):
        raise ValueError('[api.public] enabled requires a TOML boolean')
    return door if enabled else {}


def passkey_settings(origin: str) -> dict[str, str]:
    """What Kratos needs before it offers passkeys, which belong to the portal's one origin."""
    host = urlsplit(origin).hostname
    if not host:
        return {}  # the candidate's own check refuses this setting by its name
    prefix = 'SELFSERVICE_METHODS_PASSKEY_'
    return {prefix + 'ENABLED': 'true', prefix + 'CONFIG_RP_DISPLAY_NAME': 'Nora',
            prefix + 'CONFIG_RP_ID': host, prefix + 'CONFIG_RP_ORIGINS': json.dumps([origin])}


def portal_overlay(overlay: dict, origin: str, credentials: dict[str, str], *, ory: bool) -> dict:
    """The release's portal services for this host: the door gets the credentials config.toml
    names for it and, with Ory installed, its network; Kratos learns the portal's origin."""
    door = overlay['services']['public-door']
    # Compose reads literal dollars escaped.
    door['environment'].update(
        {name: value.replace('$', '$$') for name, value in credentials.items()})
    if ory:
        door['networks'].append('ory')
        overlay['services']['kratos'] = {'environment': passkey_settings(origin)}
    return overlay


def keep_host_logging(overlay: dict, release: dict) -> dict:
    """Where a host's own Compose file names a service's log driver, the release's part says
    nothing of its log. It is added last, so it would win."""
    for name, service in overlay['services'].items():
        if release.get('services', {}).get(name, {}).get('logging', {}).get('driver'):
            service.pop('logging', None)
    return overlay


def portal_images(overlay: dict, manifest: dict) -> dict[str, str]:
    """The three images to verify: Nora's own for the door, the release's, and the pinned relay."""
    images = {name: overlay['services'][name]['image'] for name in PORTAL_SERVICES}
    released = manifest['artifacts']['portal']['image']
    if (not re.fullmatch(re.escape(REGISTRY) + r'portal@sha256:[0-9a-f]{64}', released)
            or images['portal'] != released
            or images['public-door'] != manifest['services']['nora']
            or not re.fullmatch(r'alpine/socat:[0-9.]+@sha256:[0-9a-f]{64}',
                                images['portal-relay'])):
        raise ValueError('portal images differ from pinned manifest')
    return images


def portal_parts(release: dict, manifest: dict, origin: str, credentials: dict[str, str],
                 directory: Path, *, ory: bool, issuer: Issuer | None) -> tuple[dict, list[str]]:
    """The web app's images and Compose files, with its way to the issuer where one is installed."""
    overlay = portal_overlay(release[PORTAL_EXTENSION], origin, credentials, ory=ory)
    images = portal_images(overlay, manifest)
    options = overlay_file(keep_host_logging(overlay, release), 'portal', directory)
    if issuer is None:
        return images, options
    if issuer.host and not release.get(ISSUER_HOST_EXTENSION):
        raise ValueError('this release cannot serve the issuer on a host of its own, as '
                         '[api.public] issuer_url asks; deploy one that can')
    way = release[PORTAL_ISSUER_EXTENSION]
    way['services']['portal']['environment'] = issuer.routes()
    relay = way['services'][PORTAL_ISSUER]['image']
    if relay != images['portal-relay']:
        raise ValueError('the issuer relay differs from the pinned one')
    return {**images, PORTAL_ISSUER: relay}, [
        *options, *overlay_file(way, 'portal-issuer', directory)]


def remove_labelled(project: str, part: str, label: str) -> None:
    containers = run([
        'docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={project}',
        '--filter', f'label={label}'], stage=f'{part}-find-containers', output=True).splitlines()
    if containers:
        run(['docker', 'rm', '-f', *containers], stage=f'{part}-remove-containers')


def teardown_portal(project: str) -> None:
    # Only what a release labelled; run before Ory's, whose network the door may still hold.
    owned = ['--filter', f'label=com.docker.compose.project={project}',
             '--filter', f'label={PORTAL_LABEL}']
    remove_labelled(project, 'portal', PORTAL_LABEL)
    networks = run(['docker', 'network', 'ls', '-q', *owned],
                   stage='portal-find-networks', output=True).splitlines()
    if networks:
        run(['docker', 'network', 'rm', *networks], stage='portal-remove-networks')


def ory_network(project: str, part: str = 'ory', name: str = 'ory') -> str | None:
    names = run(['docker', 'network', 'ls', '--filter',
                 f'label=com.docker.compose.project={project}', '--filter',
                 f'label=com.docker.compose.network={name}', '--format', '{{.Name}}'],
                stage=f'{part}-network', output=True).splitlines()
    if len(names) > 1:
        raise ValueError('multiple Ory networks for this Compose project')
    return names[0] if names else None


def attach_ory_db(prefix: list[str], project: str, part: str = 'ory', name: str = 'ory',
                  setup: str = 'ory-provision') -> None:
    # Compose owns the network and its labels. Creating only the one-shot
    # leaves the existing database and any serving Ory containers untouched.
    run([*prefix, 'create', '--no-build', '--pull', 'never', setup],
        stage=f'{part}-create')
    network = ory_network(project, part, name)
    db = run([*prefix, 'ps', '--quiet', 'db'], stage=f'{part}-find-db', output=True).splitlines()
    if network is None or len(db) != 1:
        raise ValueError('Ory needs one running Compose database and its network')
    container = db[0]
    endpoints = json.loads(run(['docker', 'inspect', '--format',
                                '{{json .NetworkSettings.Networks}}', container],
                               stage=f'{part}-db-endpoint', output=True))
    if network in endpoints:
        if 'db' in (endpoints[network].get('Aliases') or []):
            return
        run(['docker', 'network', 'disconnect', network, container], stage=f'{part}-db-detach')
    run(['docker', 'network', 'connect', '--alias', 'db', network, container],
        stage=f'{part}-db-attach')


def activate_ory(prefix: list[str], project: str) -> None:
    attach_ory_db(prefix, project)
    options = ['--no-deps', '--pull', 'never']
    run([*prefix, 'run', *options, '--rm', '-T', 'ory-provision'], stage='ory-provision')
    for service in ORY_MIGRATIONS:
        run([*prefix, 'run', *options, '--rm', '-T', service], stage=f'ory-{service}')
    run([*prefix, 'up', *options, '--no-build', '-d', '--wait', '--wait-timeout', '90',
         *ORY_SERVERS], stage='ory-ready')


def activate_issuer(prefix: list[str], project: str) -> None:
    provision, migrate, server = ISSUER_SERVICES
    attach_ory_db(prefix, project, 'issuer', 'ory-issuer', provision)
    options = ['--no-deps', '--pull', 'never']
    for service in (provision, migrate):
        run([*prefix, 'run', *options, '--rm', '-T', service], stage=f'issuer-{service}')
    run([*prefix, 'up', *options, '--no-build', '-d', '--wait', '--wait-timeout', '90', server],
        stage='issuer-ready')


def teardown_issuer(project: str) -> None:
    teardown_ory(project, 'issuer', ISSUER_LABEL, 'ory-issuer', ('nora',))


def teardown_ory(project: str, part: str = 'ory', label: str = ORY_LABEL, name: str = 'ory',
                 consumers: tuple[str, ...] = ORY_CONSUMERS) -> None:
    project_filter = f'label=com.docker.compose.project={project}'
    remove_labelled(project, part, label)
    network = ory_network(project, part, name)
    if network is None:
        return
    # Direct detaches are retryable before the guarded owned-service recreate.
    # A foreign endpoint is left alone and makes network removal fail closed.
    for service in ('db', *consumers, 'public-door'):
        attached = run(['docker', 'ps', '-aq', '--filter', project_filter, '--filter',
                        f'label=com.docker.compose.service={service}', '--filter',
                        f'network={network}'], stage=f'{part}-find-endpoint',
                       output=True).splitlines()
        for container in attached:
            run(['docker', 'network', 'disconnect', network, container], stage=f'{part}-detach')
    run(['docker', 'network', 'rm', network], stage=f'{part}-remove-network')


def social_settings(config: dict, section: str) -> dict:
    """`[social.<section>]` while it is enabled, else nothing."""
    settings = config.get('social', {}).get(section, {})
    if not isinstance(enabled := settings.get('enabled', False), bool):
        raise ValueError(f'[social.{section}] enabled requires a TOML boolean')
    return settings if enabled else {}


def social_overlays(prefix: list[str], config: dict, nora: str, directory: Path) -> dict:
    """Compose options for each part switched on: Nora's own pinned image, with the values shared
    under the names config.toml gives them. None that the release does not carry."""
    added = {}
    for section, (part, extension, service_name, _, names) in SOCIAL_PARTS.items():
        if not (settings := social_settings(config, section)):
            continue
        overlay = release_model(prefix, f'{part}-release-config').get(extension)
        if not overlay:
            print(f'SOCIAL {section}: not in this release; it is removed', flush=True)
            continue
        service = overlay['services'][service_name]
        service['image'] = nora
        for setting, name in names.items():
            source = settings.get(setting, name)
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', source):
                raise ValueError(f'[social.{section}] {setting} is not a variable name')
            service['environment'][name] = f'${{{source}:-}}'
        added[section] = overlay_file(overlay, part, directory)
    return added


def teardown_switched_off(project: str, *, portal: object, issuer: object, social: dict,
                          ory: bool, live_call: object) -> None:
    """Take away what an earlier release ran and this one does not."""
    for service in RETIRED:
        remove_labelled(project, service, f'com.docker.compose.service={service}')
    if not portal:
        teardown_portal(project)
    if not issuer:
        teardown_issuer(project)
    for section, (part, *_) in SOCIAL_PARTS.items():
        if section not in social:
            # A volume stays: a halt must outlive being switched off and on again.
            remove_labelled(project, part, f'io.nora.release.{part}=true')
    if not live_call:
        remove_labelled(project, 'live-call', 'io.nora.release.live-call=true')
    if not ory:  # last: what stood on its network is gone by then
        teardown_ory(project)


def validate_final_compose(resolved: dict, images: dict, runtime: Path, project: str):
    if resolved['name'] != project:
        raise ValueError('Compose project differs from installed project')
    for service, image in images.items():
        definition = resolved['services'][service]
        if definition['image'] != image or 'build' in definition:
            raise ValueError('Compose differs from pinned manifest')
    mounts = [v for v in resolved['services']['nora'].get('volumes', [])
              if v['target'] == '/app/config.toml']
    if len(mounts) != 1 or Path(mounts[0]['source']) != runtime / 'config.toml':
        raise ValueError('candidate config mount differs from validated host config')
    stt = resolved['services']['stt']
    # At most 1 MB of swap: a zero does not survive a `systemctl daemon-reload`.
    memory, with_swap = (int(stt.get(k, 0)) for k in ('mem_limit', 'memswap_limit'))
    if memory != 8 * 1024**3 or not 0 <= with_swap - memory <= 1024**2:
        raise ValueError('STT requires 8 GiB without swap')


def validate_credentials(service: dict, config: Path, check: str, stage: str) -> None:
    """Run `check` in the candidate image with the service's own credentials and no network."""
    environment = service.get('environment')
    if not isinstance(environment, dict):
        return
    if any(not isinstance(v, str) or '\n' in v or '\r' in v for v in environment.values()):
        raise ValueError('invalid candidate credential environment')
    candidate_env = config.with_name(f'{stage}.env')
    # Compose renders literal dollars escaped for a second parse.
    decoded = {k: v.replace('$$', '$') for k, v in environment.items()}
    candidate_env.write_text(''.join(f'{k}={v}\n' for k, v in decoded.items()))
    candidate_env.chmod(0o600)
    run(['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
         '--env-file', str(candidate_env), '-v', f'{config}:/tmp/config.toml:ro',
         '--entrypoint', '/app/.venv/bin/python', service['image'], '-c',
         f'from pathlib import Path; {check}'], stage=stage)


def validate_social(section: str, services: dict, config: Path) -> None:
    part, _, service, module, _ = SOCIAL_PARTS[section]
    validate_credentials(
        services[service], config,
        f'import os; from {module} import build_bridge; build_bridge(os.environ)',
        f'{part}-validation')


def validate_candidate(services: dict, images: dict, config_bytes: bytes,
                       social: dict) -> list[str]:
    """Check the candidate image against the installed settings and each service's own credentials,
    and answer the Compose options that follow from those settings."""
    print('VALIDATE: candidate image against installed host config', flush=True)
    # A copy avoids Docker creating a missing mount source in the runtime directory.
    # This directory must be bind-mounted at the SAME path in Periphery and the host.
    with tempfile.TemporaryDirectory(prefix='nora-config-check-',
                                     dir=Path(__file__).parent) as temporary:
        config = Path(temporary) / 'config.toml'
        config.write_bytes(config_bytes)
        config.chmod(0o600)
        run(['docker', 'run', '--rm', '--network', 'none',
             '--user', f'{os.getuid()}:{os.getgid()}',
             '-v', f'{config}:/tmp/config.toml:ro', '--entrypoint', '/app/.venv/bin/nora',
             images['nora'], 'config', 'validate', '--config', '/tmp/config.toml'],  # noqa: S108 -- container path
            stage='config-validation')
        settings = tomllib.loads(config_bytes.decode()).get('settings', {})
        alone = ', reads_settings=False' if settings.get('source') == 'database' else ''
        for service, check, stage in CANDIDATE_CHECKS:
            if service in images:
                validate_credentials(services[service], config,
                                     check.replace('FILE_ALONE', alone), stage)
        for section in social:
            validate_social(section, services, config)
        # Derive grants from the exact copied config the candidate validated.
        return stt_overlay(config, Path(__file__).parent)


def apply_release(prefix: list[str], manifest: dict, runtime: Path, project: str) -> None:
    """Under the shared lock, allow preflight retries but never repeat a failed recreation."""
    with tempfile.TemporaryDirectory(prefix='nora-release-', dir=Path(__file__).parent) as private:
        _apply_release(prefix, manifest, runtime, project, Path(private))


def _apply_release(prefix: list[str], manifest: dict, runtime: Path, project: str,
                   private: Path) -> None:
    images = expected_images(manifest)
    selected = {key: manifest[key] for key in ('version', 'commit', 'services')}
    fingerprint = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    marker = Path(__file__).with_name('release-attempt.json')
    if marker.exists() and json.loads(marker.read_text())['manifest_sha256'] == fingerprint:
        raise RuntimeError('candidate blocked after failed/interrupted deployment; '
                           'inspect privately')
    try:
        import secret_delivery as delivery
    except ModuleNotFoundError:
        from scripts import secret_delivery as delivery
    config_bytes = (runtime / 'config.toml').read_bytes()
    settings = tomllib.loads(config_bytes.decode())
    ory, door = deploy_ory_enabled(settings), portal_settings(settings)
    issuer = installed_issuer(settings) if ory else None
    if ory:
        validate_ory_credentials(delivery.source(runtime), settings, issuer)
    prefix = [*prefix, *delivery.prepare(
        runtime, output_directory=Path(__file__).parent / '.secret-delivery')]
    if ory:
        prefix = [*prefix, *ory_overlay(prefix, private, issuer)]
    release = release_model(prefix, 'portal-release-config') if door else {}
    portal = release.get(PORTAL_EXTENSION)
    if portal:
        if (told := runtime / 'instances/.neighbours').is_dir():  # who else is here, to read
            portal['services']['public-door']['volumes'].append(f'{told}:/app/instances:ro')
        added, options = portal_parts(
            release, manifest, door.get('portal_origin', ''),
            delivery.public_door_credentials(settings, delivery.source(runtime)), private,
            ory=ory, issuer=issuer)
        images, prefix = {**images, **added}, [*prefix, *options]
    elif door:
        print('PORTAL: this release carries no web app; its services are removed', flush=True)
    social = social_overlays(prefix, settings, images['nora'], private)
    images = {**images, **{SOCIAL_PARTS[section][2]: images['nora'] for section in social}}
    prefix = [*prefix, *itertools.chain(*social.values())]
    wanted = bool(portal and delivery.live_call_settings(settings))
    live_call = release.get(LIVE_CALL_EXTENSION) if wanted else None
    if wanted and not live_call:
        print('LIVE CALLS: this release carries no call host; nobody can call', flush=True)
    if live_call:
        prefix = [*prefix, *overlay_file(delivery.live_call_overlay(
            live_call, images['nora'], settings, delivery.source(runtime)), 'live-call', private)]
        images = {**images, 'call-host': images['nora']}
    # Resolve only in this captured host process; never return this config to Komodo.
    resolved = json.loads(run([*prefix, 'config', '--format', 'json'],
                              stage='compose-config', output=True))
    validate_final_compose(resolved, images, runtime, project)
    delivery.validate_bridge_credentials(resolved, settings)
    delivery.validate_voice_credentials(resolved, settings)
    request = Path(__file__).with_name('config-reload.json')
    reload = reload_services(resolved, images, request)
    nora = resolved['services']['nora']
    if any(v['target'] in ('/app/nora/doctrine', '/app/nora/prompts/reflection')
           for v in nora.get('volumes', [])):
        raise ValueError('release instructions must come from the image')
    # Pull every candidate before stopping any running service. Infrastructure is excluded.
    print('PULL: fetch every owned image before recreation', flush=True)
    run([*prefix, 'pull', *images, *(ORY_SERVICES if ory else ()),
         *(ISSUER_SERVICES if issuer else ())], stage='pull')
    prefix = [*prefix, *validate_candidate(resolved['services'], images, config_bytes, social)]
    resolved = json.loads(run([*prefix, 'config', '--format', 'json'],
                              stage='final-compose-config', output=True))
    validate_final_compose(resolved, images, runtime, project)
    reload = reload_services(resolved, images, request)
    spec = importlib.util.spec_from_file_location('verify_deploy',
                                                 Path(__file__).with_name('verify-deploy.py'))
    if spec is None or spec.loader is None:
        raise RuntimeError('installed verifier missing')
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    # The standalone verifier includes raw Docker stderr in SystemExit. Keep its
    # subprocesses behind this wrapper's private diagnostic boundary as well.
    verifier._docker = lambda *args: run(['docker', *args], stage='readback', output=True)
    baseline = {row['container_id']: row['restarts']
                for row in verifier.containers_for_services(project, set(images))}
    migrate_apart(prefix, delivery.source(runtime))
    teardown_switched_off(project, portal=portal, issuer=issuer, social=social, ory=ory,
                          live_call=live_call)
    if ory:
        activate_ory(prefix, project)
        if issuer:
            activate_issuer(prefix, project)
    # Only recreation can change the running cohort. Write BEFORE it so process
    # death, partial recreation and verifier SystemExit all leave the candidate blocked.
    temporary = marker.with_suffix('.tmp')
    temporary.write_text(json.dumps({'manifest_sha256': fingerprint,
                                     'version': manifest['version'], 'commit': manifest['commit']}))
    temporary.chmod(0o600)
    temporary.replace(marker)
    print('RECONCILE: owned services; explicit config reload if requested', flush=True)
    verifier.finish(project, set(images))  # what a killed attempt left made and not started
    reconcile_services(prefix, images, reload)
    print('READBACK: exact service membership, image IDs, health and version', flush=True)
    verifier.verify_services(project, images, baseline=baseline)
    stamp = json.loads(run([*prefix, 'exec', '-T', 'nora', '/app/.venv/bin/python', '-c',
                            'import json; print(json.dumps(json.load(open('
                            '"/app/nora/version.json"))))'], stage='stamp-readback', output=True))
    if (stamp['version'], stamp['commit']) != (manifest['version'], manifest['commit']):
        raise ValueError('running Nora stamp differs from release')
    receipt = Path(__file__).with_name('release-deploy.json')
    candidate = receipt.with_suffix('.tmp')
    candidate.write_text(json.dumps(manifest, indent=2) + '\n')
    candidate.replace(receipt)
    if reload:
        request.unlink()  # consumed only after the whole cohort and stamp are verified
    marker.unlink()  # only a fully verified transaction clears the outstanding attempt
    print(f'VERIFIED: deployed {manifest["version"]}; receipt recorded on host')


def migrate_apart(prefix: list[str], values: dict[str, str]) -> None:
    """Where the schema has its own owner (`nora instance`), no process of hers can migrate."""
    if owner := values.get('NORA_OWNER_DATABASE_URL'):
        run([*prefix, 'run', '--rm', '-T', '--no-deps', '-e', 'DATABASE_URL', 'nora',
             '--config', 'config.toml', 'migrate'], stage='migrate', env={'DATABASE_URL': owner})


def bring_the_others(manifest: dict, runtime: Path, project: str, *, well: bool) -> None:
    """The agents beside the first (scripts/instance), where this host has the program for them."""
    if Path(__file__).with_name('instance').is_dir():
        importlib.import_module(f'{"scripts." if __package__ else ""}instance.beside').follow(
            manifest, runtime, project, Path(__file__).parent, well=well)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-root', type=Path, required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    prefix, operation = compose_prefix(command)
    if operation == 'config':
        # Komodo stores this output. Resolve no host env values or paths here.
        print(run([*prefix, 'config', '--no-interpolate', '--no-env-resolution',
                   '--no-path-resolution'], stage='config-discovery', output=True), end='')
        return
    if not args.runtime_root.is_absolute() or not re.fullmatch(r'[a-z0-9_-]+', args.project):
        raise ValueError('install an absolute runtime path and fixed Compose project')
    # flock -o closes the descriptor for descendants; all manual deploys share this lock.
    if os.environ.get('NORA_DEPLOY_LOCKED') != '1':
        env = {**os.environ, 'NORA_DEPLOY_LOCKED': '1'}
        os.execvpe('flock',  # noqa: S606,S607 -- existing host lock protocol
                  ['flock', '-o', '-E', '75', '-w', '900',
                            '/run/nora-deploy.lock',  # same host inode; non-sticky parent
                            sys.executable, __file__, *sys.argv[1:]], env)
    manifest = json.loads(Path('release.json').read_text())
    faults, where = [], (manifest, args.runtime_root, args.project)
    for step in (lambda: apply_release(prefix, *where),
                 lambda: bring_the_others(*where, well=not faults)):
        try:
            step()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 -- told once all had their turn
            faults.append(exc)
    if faults:
        raise faults[0]


if __name__ == '__main__':
    try:
        main()
    except CommandError as error:
        print(f'FAILED: {error}; no successful receipt was recorded', file=sys.stderr)
        exit_code = error.returncode if error.returncode > 0 else 128 - error.returncode
        raise SystemExit(exit_code) from None
    except (ValueError, RuntimeError, KeyError, OSError, json.JSONDecodeError) as error:
        # Do not echo data or command argv: they can contain private host configuration.
        print(f'FAILED: release deployment ({type(error).__name__}); '
              'no successful receipt was recorded', file=sys.stderr)
        raise SystemExit(1) from None
