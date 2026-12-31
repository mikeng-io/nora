"""Publish release images and render Komodo's Git-backed desired state.

Runs on trusted release/master jobs, never on the deployment host. No host credentials.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path
from typing import IO, cast

import yaml

BUILDS = {
    'http-egress': ('deploy/http-egress', 'deploy/http-egress/Dockerfile'),
    'nora': ('.', 'Dockerfile'),
    'stt': ('deploy/stt', 'deploy/stt/Dockerfile'),
    'voice-sidecar': ('deploy/voice-sidecar', 'deploy/voice-sidecar/Dockerfile'),
    'voice-wake': ('deploy/voice-wake', 'deploy/voice-wake/Dockerfile'),
    'face-recogniser': ('deploy/face-recogniser', 'deploy/face-recogniser/Dockerfile'),
    'signal-bridge': ('.', 'deploy/signal-bridge/Dockerfile'),
    'discord-bridge': ('.', 'deploy/discord-bridge/Dockerfile'),
    'whatsapp-bridge': ('deploy/whatsapp-bridge', 'deploy/whatsapp-bridge/Dockerfile'),
    'instagram-bridge': ('deploy/instagram-bridge', 'deploy/instagram-bridge/Dockerfile'),
    'bridge-projection': ('.', 'deploy/bridge-projection/Dockerfile'),
    'portal': ('.', 'deploy/portal/Dockerfile'),
    'telegram-bridge': ('.', 'deploy/telegram-bridge/Dockerfile'),
}
# Built and pinned like the rest, but not every installation runs them, so `services` omits them.
# An operator starts one by its Compose profile; the wrapper starts those of PORTAL_EXTENSION.
OPT_IN = frozenset({'face-recogniser', 'portal', 'telegram-bridge'})
# A service that a Compose file of its own describes: the profile it is behind, and the file.
OVERLAYS = {'telegram-bridge': ('telegram', 'deploy/telegram-bridge/compose.yaml')}
# Built for arm64 too, under the public tags alone. Never signal-bridge: its recipe says why.
MULTI_ARCH = ('nora', 'portal', 'bridge-projection', 'discord-bridge', 'telegram-bridge',
              'whatsapp-bridge', 'instagram-bridge', 'http-egress')
PORTAL_EXTENSION = 'x-nora-portal'
LIVE_CALL_EXTENSION = 'x-nora-live-call'
#: Services of the extensions that run Nora's own image.
OF_NORA = ('public-door', 'call-host')
# Reviewed recipes: pinned external images, locked language dependencies, no
# inputs outside their context. A changed recipe builds until reviewed here.
REUSE_RECIPES = {
    'http-egress': 'e76622fa8e64ada65b2e3a0e73d69a59b9b257220295e545bc365e3767318e31',
    'stt': '48a97147526cad04b69a5c08c4a5c34f3839e8d40c5d36a7541cc1bacfa76168',
    'voice-sidecar': '75e2c3ffadcac1db1cbcad7a57d29e8d9468b071e7145e8d90b696fd2d4f7532',
    'voice-wake': '07adf1ebfc31508963b0298917adf03aa5cae5951dff85df2cf48572414aa101',
    'face-recogniser': '70e18df0c17c3c9bf3c6abd8461700b360f1613f975c6f57f8bec35a4d3624f8',
    'signal-bridge': '0c7d954e9beb8c171d033ed24676372c1fc444f4a124bc13c42031026d9ccc7e',
    'discord-bridge': '5aa1966ed2611435e29f0c526d2028ae557b9d194ffb0b6adc4c5fd848739416',
    'whatsapp-bridge': '666941f37a6238faaea6005cfaad3c0cacada9b28442e42efc10aa7177aa40cc',
    'instagram-bridge': '50166e262042865efc2198708e8fb953f2a742cf570e93b15994d5d62f8007fd',
    'bridge-projection': 'd967f3b75341102f1d3d0d983104467d62f45b416d55051ca70c4e02fb8fc80d',
    'telegram-bridge': '3743c5dfcded996efdb84ebc7dbfb4df5a4f06ec82049423aea39973234b63fd',
}

# Python entrypoints whose images COPY the whole nora tree but execute only a
# transitive local-import closure. Their build input is that closure (plus the
# files beside reached modules a package may read at runtime), NOT the whole
# repo tree — an app-only change must keep these images' digests, which is
# what lets an app-only release leave the bridge fleet and its containers
# untouched (design/platform-bridges §05).
PYTHON_ENTRIES = {
    'signal-bridge': 'deploy/signal-bridge/wrapper.py',
    'discord-bridge': 'deploy/discord-bridge/entry.py',
    'bridge-projection': 'deploy/bridge-projection/entry.py',
    'telegram-bridge': 'deploy/telegram-bridge/entry.py',
}
# Package roots an entrypoint may reach into. An import under a local root
# that resolves to nothing is a missing dependency — the fingerprint refuses
# rather than silently hashing a smaller set.
_LOCAL_ROOTS = ('nora', 'deploy')

UPSTREAM, UPSTREAM_REGISTRY = 'mikeng-io/nora', 'ghcr.io/mikeng-io/nora-'
REGISTRY = os.environ.get('NORA_IMAGE_REGISTRY') or UPSTREAM_REGISTRY  # a fork sets its own
AMD64, ARM64 = 'linux/amd64', 'linux/arm64'
TAG = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
VERSION = re.compile(TAG.pattern + r'(?:-([1-9][0-9]*)-g([0-9a-f]{7,40}))?')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def run(*command: str) -> str:
    return subprocess.check_output(command, text=True).strip()  # noqa: S603


def validate_identity(version: str, commit: str, channel: str) -> tuple[int, ...]:
    match = VERSION.fullmatch(version)
    if not match or not SHA.fullmatch(commit) or channel not in ('release', 'master'):
        raise ValueError('invalid deployment version, commit or channel')
    if match[4] and (channel != 'master' or not commit.startswith(match[5])):
        raise ValueError('snapshot stamp must describe the master source commit')
    return tuple(map(int, match.groups()[:3]))


def validate_manifest(manifest: dict, *, previous: bool = False) -> None:
    validate_identity(manifest['version'], manifest['commit'], manifest.get('channel', 'release'))
    services = manifest['services']
    builds = set(BUILDS)
    if previous and 'http-egress' not in services:
        builds.remove('http-egress')
    artifacts = manifest.get('artifacts', {})
    if previous:  # releases before one of them was built
        builds -= OPT_IN - set(artifacts)
    if previous and 'signal-cli' in services:
        builds = builds - {'signal-bridge', 'discord-bridge', 'bridge-projection'} | {'signal-cli'}
    if previous and 'alert-bridge' in services:
        builds.add('alert-bridge')
    if previous:  # releases before the site moved out, and before the old web app went
        builds |= {'site', 'app'} & set(services)
    if set(services) != builds - OPT_IN | {'presence', 'analytics'}:
        raise ValueError('deployment service set differs from owned cohort')
    images = {**{n: a['image'] for n, a in artifacts.items() if n in OPT_IN}, **services}
    for name, image in images.items():
        owner = 'nora' if name in ('presence', 'analytics') else name
        prefix = f'{REGISTRY}{owner}@'
        if not image.startswith(prefix) or not DIGEST.fullmatch(image[len(prefix):]):
            raise ValueError(f'invalid image digest for {name}')
    if len({services[s] for s in ('nora', 'presence', 'analytics')}) != 1:
        raise ValueError('shared Nora services must use one image')
    if 'artifacts' in manifest:
        if set(artifacts) != builds:
            raise ValueError('incomplete artifact provenance')
        for name, artifact in artifacts.items():
            validate_artifact(name, artifact, images[name])
        if any(artifacts['nora'][k] != manifest[k]
               for k in ('version', 'commit', 'channel')):
            raise ValueError('Nora artifact stamp must match selected release')


def with_overlays(compose: dict, commit: str = '') -> dict:
    """The model with each service of OVERLAYS, off behind its profile, and what its file adds to
    the others. The file is read at `commit`, else in the checkout."""
    if set(OVERLAYS) <= set(compose['services']):
        return compose
    result = copy.deepcopy(compose)
    for name, (profile, path) in OVERLAYS.items():
        text = run('git', 'show', f'{commit}:{path}') if commit else Path(path).read_text()
        for service, added in yaml.safe_load(text)['services'].items():
            if service == name:
                result['services'][name] = {**added, 'profiles': [profile]}
                continue
            base = result['services'][service]
            for key, value in added.items():  # anything but a list or a mapping is a TypeError
                base[key] = base[key] + value if isinstance(value, list) else {**base[key], **value}
    return result


def source_model(commit: str) -> dict:
    return with_overlays(yaml.safe_load(run('git', 'show', f'{commit}:docker-compose.yml')), commit)


def released_services(compose: dict) -> dict:
    """Every service a release describes, those of the web app's and the calls' included."""
    compose = with_overlays(compose)
    return {**compose['services'], **{
        name: service for extension in (PORTAL_EXTENSION, LIVE_CALL_EXTENSION)
        for name, service in compose.get(extension, {}).get('services', {}).items()}}


def validate_builds(compose: dict) -> None:
    built = {name: svc['build'] for name, svc in released_services(compose).items()
             if 'build' in svc}
    if set(built) != set(BUILDS):
        raise ValueError('release images must cover every build service exactly')
    for name, definition in built.items():
        value = {'context': definition} if isinstance(definition, str) else definition
        context, dockerfile = BUILDS[name]
        actual_context = Path(value['context']).as_posix()
        actual_dockerfile = (
            Path(actual_context) / value.get('dockerfile', 'Dockerfile')).as_posix()
        args = ({'NORA_VERSION': '${NORA_VERSION:-}', 'NORA_GIT_SHA': '${NORA_GIT_SHA:-}',
                 'NORA_BUILT_AT': '${NORA_BUILT_AT:-}'} if name == 'nora' else {})
        if (actual_context != context or actual_dockerfile != dockerfile
                or value.get('args', {}) != args
                or value.get('network', 'host') != 'host'
                or set(value) - {'context', 'dockerfile', 'network', 'args'}):
            raise ValueError('review changed Compose build inputs before publishing')


def tell_written_files(compose: dict) -> None:
    """Label each service with a digest of the files the release writes into it: Compose keeps a
    running container when only their words changed, so Kratos would keep the old settings."""
    laid_over = (part for name, part in compose.items() if name.startswith('x-'))
    for part in (compose, *(part for part in laid_over if isinstance(part, dict))):
        for svc in part.get('services', {}).values():
            if written := [part['configs'][one['source']] for one in svc.get('configs', [])]:
                digest = hashlib.sha256(json.dumps(written, sort_keys=True).encode()).hexdigest()
                # A dictionary of its own: these services share one in the file.
                svc['labels'] = {**svc.get('labels', {}), 'io.nora.files': digest[:16]}


def render(compose: dict, images: dict, tag: str, commit: str,
           channel: str = 'release') -> tuple[dict, dict]:
    validate_identity(tag, commit, channel)
    validate_builds(compose)
    if set(images) != set(BUILDS):
        raise ValueError('release images must cover every build service exactly')
    for name, image in images.items():
        prefix = f'{REGISTRY}{name}@'
        if not image.startswith(prefix) or not DIGEST.fullmatch(image[len(prefix):]):
            raise ValueError(f'invalid image digest for {name}')
    result = copy.deepcopy(with_overlays(compose))
    services = {**images, 'presence': images['nora'], 'analytics': images['nora']}
    for name, svc in released_services(result).items():
        svc.pop('build', None)
        if name in services or name in OF_NORA:
            svc['image'] = services.get(name, images['nora'])
        mounts = []
        for mount in svc.get('volumes', []):
            if not isinstance(mount, str):
                raise ValueError('review new long-form volume before releasing')
            if mount in ('./nora/doctrine:/app/nora/doctrine:ro',
                         './nora/prompts/reflection:/app/nora/prompts/reflection:ro'):
                continue
            mount = mount.replace(':-./', ':-${NORA_RUNTIME_ROOT:?}/')
            if mount.startswith('./'):
                mount = '${NORA_RUNTIME_ROOT:?}/' + mount[2:]
            mounts.append(mount)
        if 'volumes' in svc:
            svc['volumes'] = mounts
    tell_written_files(result)
    deployed = {name: image for name, image in services.items() if name not in OPT_IN}
    return result, {'version': tag, 'commit': commit, 'channel': channel, 'services': deployed}


def api(repo: str, path: str, body: dict | None = None):
    command = ['gh', 'api', f'repos/{repo}' + (f'/{path}' if path else '')]
    if body is not None:
        command += ['--method', 'POST', '--input', '-']
    output = subprocess.check_output(  # noqa: S603 -- fixed gh API argv
        command, input=json.dumps(body) if body is not None else None, text=True)
    return json.loads(output)


def require_publisher(repo: str) -> None:
    """Upstream, or a fork that says where its own images go."""
    if not re.fullmatch(r'[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9][a-z0-9._/-]*', REGISTRY):
        raise ValueError('NORA_IMAGE_REGISTRY must be the beginning of an image name')
    if repo != UPSTREAM and REGISTRY == UPSTREAM_REGISTRY:
        raise ValueError('a fork publishes under its own NORA_IMAGE_REGISTRY')


def validate_release(tag: str, repo: str, *, checkout: bool = True) -> str:
    require_publisher(repo)
    if not TAG.fullmatch(tag):
        raise ValueError('only stable Nora releases may publish')
    commit = run('git', 'rev-parse', f'{tag}^{{commit}}')
    if checkout and run('git', 'rev-parse', 'HEAD') != commit:
        raise ValueError('checkout must be the exact release commit')
    run('git', 'merge-base', '--is-ancestor', commit, 'origin/master')
    release = api(repo, f'releases/tags/{tag}')
    if release['draft'] or release['prerelease'] or release['tag_name'] != tag:
        raise ValueError('release must be published and stable')
    return commit


def require_ci(repo: str, commit: str) -> None:
    """Require both latest exact-source master push runs."""
    for workflow in ('ci.yml', 'complete.yml'):
        result = api(repo, f'actions/workflows/{workflow}/runs'
                     f'?branch=master&event=push&head_sha={commit}&per_page=1')
        runs = result['workflow_runs']
        error = f'successful trusted CI required for the exact source ({workflow})'
        if not result['total_count'] or len(runs) != 1:
            raise ValueError(error)
        ci = runs[0]
        if not (ci['head_sha'] == commit and ci['head_branch'] == 'master'
                and ci['event'] == 'push' and ci['path'] == f'.github/workflows/{workflow}'
                and ci['repository']['full_name'] == repo
                and ci['head_repository']['full_name'] == repo
                and ci['status'] == 'completed' and ci['conclusion'] == 'success'):
            raise ValueError(error)


def select(repo: str, channel: str, tag: str, candidate: str) -> dict:
    """Resolve the source once, before granting any job registry write permission."""
    if channel == 'master':
        require_publisher(repo)
        if not (repo == os.environ.get('GITHUB_REPOSITORY')
                and os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
                and os.environ.get('GITHUB_REF') == 'refs/heads/master'
                and {os.environ.get(f'GITHUB_{who}') for who in ('ACTOR', 'TRIGGERING_ACTOR')}
                == {repo.partition('/')[0]}
                and os.environ.get('MASTER_DEPLOY_ENABLED') == 'true'):
            raise ValueError('master deployment requires an admitted owner dispatch on master')
        if tag:
            raise ValueError('master deployment does not accept a release tag')
        if api(repo, '')['default_branch'] != 'master':
            raise ValueError('master must be the trusted default branch')
        commit = api(repo, 'git/ref/heads/master')['object']['sha']
        if (not SHA.fullmatch(commit) or (candidate and candidate != commit)
                or os.environ.get('GITHUB_SHA') != commit
                or run('git', 'rev-parse', 'HEAD') != commit):
            raise ValueError('stale/mismatched master source; dispatch again from current master')
        require_ci(repo, commit)
        tag = run('git', 'describe', '--tags', '--match', 'v[0-9]*', commit)
    else:
        commit = validate_release(tag, repo, checkout=False)
    validate_identity(tag, commit, channel)
    validate_builds(source_model(commit))
    refs = api(repo, 'git/matching-refs/heads/deployments')
    heads = [r['object']['sha'] for r in refs if r['ref'] == 'refs/heads/deployments']
    if len(heads) > 1:
        raise ValueError('ambiguous previous deployment state')
    previous = heads[0] if heads else ''
    previous_manifest(repo, previous)  # unavailable/malformed state refuses selection
    return {'commit': commit, 'version': tag, 'channel': channel,
            'matrix': list(BUILDS), 'previous': previous,
            **({'arm64': list(MULTI_ARCH)} if channel == 'release' else {})}


def validate_source(repo: str, channel: str, version: str, commit: str) -> str:
    if channel == 'release':
        actual = validate_release(version, repo)
        if commit and actual != commit:
            raise ValueError('release tag differs from the selected source')
        return actual
    validate_identity(version, commit, channel)
    require_publisher(repo)
    if run('git', 'rev-parse', 'HEAD') != commit:
        raise ValueError('checkout must be the selected Nora source')
    run('git', 'merge-base', '--is-ancestor', commit, 'origin/master')
    if run('git', 'describe', '--tags', '--match', 'v[0-9]*', commit) != version:
        raise ValueError('version differs from the selected source stamp')
    require_ci(repo, commit)
    return commit


def previous_manifest(repo: str, ref: str) -> dict:
    if not ref:
        return {}
    if not SHA.fullmatch(ref):
        raise ValueError('previous deployment must be an immutable Git commit')
    value = api(repo, f'contents/release.json?ref={ref}')
    manifest = json.loads(base64.b64decode(value['content']))
    validate_manifest(manifest, previous=True)
    return manifest


def _module_names(source: str, current: str) -> tuple[set[str], set[str]]:
    """(required, speculative) module names a file imports.

    Required: every `import a.b.c` target and every `from a.b import …`
    module — Python fails the import if these do not resolve. Speculative:
    `from a.b import c` may bind the submodule `a.b.c`, or `c` may be an
    attribute — resolve it if it exists, never require it. Relative imports
    resolve against the file's package.
    """
    import ast
    tree = ast.parse(source, filename=current)
    required, speculative = set(), set()
    package = current.rsplit('/', 1)[0].replace('/', '.') if '/' in current else ''
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            required.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split('.')
                base = '.'.join(parts[:len(parts) - node.level + 1])
            else:
                base = ''
            module = '.'.join(p for p in (base, node.module or '') if p)
            if module:
                required.add(module)
            speculative.update(
                '.'.join(p for p in (module or base, a.name) if p)
                for a in node.names if a.name != '*')
    return required, speculative


class _Tree:
    """One commit's tracked object ids and lazily read texts, over two Git processes.

    `text` decodes exactly as `run('git', 'show', ...)` did (locale encoding,
    universal newlines, stripped), so fingerprints are unchanged by batching.
    """

    def __init__(self, commit: str, *paths: str) -> None:
        listing = subprocess.check_output(  # noqa: S603
            ['git', 'ls-tree', '-r', '-z', commit, '--', *paths])  # noqa: S607
        self.oids: dict[str, str] = {}
        for record in filter(None, listing.split(b'\0')):
            meta, path = record.split(b'\t', 1)
            self.oids[path.decode()] = meta.split()[2].decode()
        self._batch = subprocess.Popen(
            ['git', 'cat-file', '--batch'],  # noqa: S607
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._in = cast(IO[bytes], self._batch.stdin)
        self._out = cast(IO[bytes], self._batch.stdout)

    def text(self, path: str) -> str:
        self._in.write(self.oids[path].encode() + b'\n')
        self._in.flush()
        header = self._out.readline().split()
        if len(header) != 3:
            raise ValueError(f'git cat-file could not read {path}')
        raw = self._out.read(int(header[2]) + 1)[:-1]
        return io.TextIOWrapper(io.BytesIO(raw)).read().strip()

    def close(self) -> None:
        self._in.close()
        if self._batch.wait() != 0:
            raise subprocess.CalledProcessError(self._batch.returncode, 'git cat-file --batch')


def _bridge_input_blob(tree: _Tree, path: str) -> str:
    """Exclude generated app versions, retaining code and dependency inputs."""
    if path not in {'nora/__init__.py', 'pyproject.toml', 'uv.lock'}:
        return tree.oids[path]
    text = tree.text(path)
    if path == 'nora/__init__.py':
        content = re.sub(r'(?m)^(__version__ = )"[^"\n]+"$',
                         r'\1"<app-release>"', text, count=1)
    else:
        data = tomllib.loads(text)
        if path == 'pyproject.toml':
            project = data.get('project', {})
            if project.get('name') == 'nora':
                project.pop('version', None)
        else:
            for package in data.get('package', []):
                if (package.get('name') == 'nora'
                        and package.get('source') == {'editable': '.'}):
                    package.pop('version', None)
        content = json.dumps(data, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(content.encode()).hexdigest()


def _closure_fingerprint(commit: str, entry: str) -> str:
    """Content digest of an entrypoint's transitive local-import closure.

    Walks `git show` sources through `nora/` and `deploy/`; every reached file
    contributes its content hash. Generated application versions are excluded;
    code and dependency changes still invalidate the image. Importing a.b.c
    executes the ancestor __init__.py files, so they join the walk too. Non-code inputs are bound
    to their mechanism, not swept by proximity: a file is an input only when
    a reached module resolves it relative to `__file__` (the pattern
    migrations_runner uses for its alembic dir), when it sits in the
    entrypoint's own deploy dir, or when it is the dependency lock pair
    `uv sync` reads — an injected-path corpus like nora/doctrine's is data
    the app hands its loader, not package data these processes read, so it
    is correctly absent. A local-rooted import that resolves to nothing
    fails closed: refusing to fingerprint is how a missing dependency
    becomes a build refusal instead of a silently stale bridge.
    """
    tree = _Tree(commit, *_LOCAL_ROOTS, 'pyproject.toml', 'uv.lock')
    try:
        return _closure_digest(tree, entry)
    finally:
        tree.close()


def _closure_digest(tree: _Tree, entry: str) -> str:
    tracked = set(tree.oids)
    entry_dir = entry.rsplit('/', 1)[0]
    reached = set()
    data_dirs = {entry_dir}
    queue = [entry]
    while queue:
        path = queue.pop()
        if path in reached or path not in tracked:
            continue
        reached.add(path)
        text = tree.text(path)
        # Path(__file__).resolve().parent / "migrations"-style bindings: the
        # one mechanism by which a package reads data beside its code.
        own_dir = path.rsplit('/', 1)[0] if '/' in path else ''
        for match in re.finditer(r'Path\(__file__\)([^\n]*)', text):
            tail = match.group(1)
            ups = tail.count('.parent')
            base = own_dir.split('/')
            base = base[:max(1, len(base) - max(0, ups - 1))]
            segments = re.findall(r'/\s*[\'"]([^\'"]+)[\'"]', tail)
            data_dirs.add('/'.join([*base, *segments]) if segments
                          else '/'.join(base))
        required, speculative = _module_names(text, path)
        for module in required | speculative:
            base = module.replace('.', '/')
            parts = base.split('/')
            # The module itself plus every ancestor __init__.py — importing
            # a.b.c executes a/__init__.py and a/b/__init__.py on the way.
            leaf = [c for c in (f'{base}.py', f'{base}/__init__.py')
                    if c in tracked]
            if len(parts) == 1:
                # A flat script may import a sibling file in its own dir.
                leaf += [f'{entry_dir}/{base}.py'] * (
                    f'{entry_dir}/{base}.py' in tracked)
            ancestors = [c for c in (
                '/'.join(parts[:i]) + '/__init__.py'
                for i in range(1, len(parts))) if c in tracked]
            if not leaf and module in required and parts[0] in _LOCAL_ROOTS:
                raise ValueError(
                    f'unresolved local import {module!r} from {path}')
            queue.extend(leaf + ancestors)
    reached |= {'pyproject.toml', 'uv.lock'} & tracked
    reached |= {p for p in tracked
                if any(p == d or p.startswith(d + '/') for d in data_dirs)}
    blob = '\n'.join(
        f'{p}:{_bridge_input_blob(tree, p)}' for p in sorted(reached))
    return 'closure:' + hashlib.sha256(blob.encode()).hexdigest()


def build_inputs(name: str, commit: str, external: dict | None = None) -> dict:
    """Complete build-input evidence, scoped to what the image actually consumes.

    Builds consume an archive of this tree, not the dependency-populated checkout.
    Whole-context components fingerprint the context tree: ignored files count
    too, false rebuilds are preferable to false reuse. PYTHON_ENTRIES components
    fingerprint their transitive local-import closure instead — the only nora/
    bytes their runtime can execute — so an app-only change keeps bridge and
    publisher digests and leaves their containers running (§05). Remote apt
    indexes are not a freshness trigger; reuse selects the previously built
    output of the same reviewed recipe, not a claim of bit-reproducible
    rebuilding.
    """
    context, dockerfile = BUILDS[name]
    # Hash exact bytes (run strips trailing whitespace, unsuitable for this proof).
    recipe_bytes = subprocess.check_output(['git', 'show', f'{commit}:{dockerfile}'])  # noqa: S603,S607 -- fixed Git command
    workflow_ref = os.environ.get('GITHUB_WORKFLOW_SHA', commit)
    if not SHA.fullmatch(workflow_ref):
        raise ValueError('invalid publisher workflow revision')
    workflow = run('git', 'rev-parse', f'{workflow_ref}:.github/workflows/release-images.yml')
    if name in PYTHON_ENTRIES:
        tree = _closure_fingerprint(commit, PYTHON_ENTRIES[name])
        if b'\nCOPY plugins/ ' in recipe_bytes:
            # Entry points name a plugin's modules, no import does. The plugin's own imports
            # are not followed: the image keeps its nora tree, and only the plugin's settings
            # must match the config.
            files = [line for line in run('git', 'ls-tree', '-r', commit, 'plugins').splitlines()
                     if '/tests/' not in line]
            tree += ':plugins:' + hashlib.sha256('\n'.join(files).encode()).hexdigest()
    else:
        tree = run('git', 'rev-parse', f'{commit}:' + ('' if context == '.' else context))
    return {'context': tree, 'dockerfile': hashlib.sha256(recipe_bytes).hexdigest(),
            'publisher': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'workflow': workflow, 'platform': AMD64,
            'external': external or {},
            'reusable': name != 'nora' and REUSE_RECIPES.get(name) == (
                hashlib.sha256(recipe_bytes).hexdigest())}


def validate_artifact(name: str, artifact: dict, image: str) -> None:
    validate_identity(artifact['version'], artifact['commit'], artifact['channel'])
    if artifact['name'] != name or artifact['image'] != image:
        raise ValueError('artifact provenance differs from selected image')
    inputs = artifact['inputs']
    if not isinstance(inputs, dict):
        raise ValueError('artifact has no build input evidence')
    external = inputs['external']
    if not isinstance(external, dict) or (external and name not in ('signal-bridge', 'signal-cli')):
        raise ValueError('unexpected external build inputs')
    archives = [f for f in external if f.endswith('.tar.gz')]
    signal_path = 'deploy/signal-cli/' if name == 'signal-bridge' else ''
    if name in ('signal-bridge', 'signal-cli') and (len(archives) != 1 or set(external) != {
            archives[0], archives[0] + '.asc'} or not all(
            re.fullmatch(signal_path + r'signal-cli-[0-9.]+\.tar\.gz(?:\.asc)?', f)
            and re.fullmatch(r'[0-9a-f]{64}', digest) for f, digest in external.items())):
        raise ValueError('missing verified Signal input evidence')


def reusable_artifact(name: str, inputs: dict, previous: dict) -> dict | None:
    artifact = previous.get('artifacts', {}).get(name)
    if not artifact or not inputs['reusable'] or artifact.get('inputs') != inputs:
        return None
    validate_artifact(
        name, artifact, artifact['image'] if name in OPT_IN else previous['services'][name])
    # Registry availability is checked before choosing reuse. Failure refuses the
    # job, never turns unknown evidence into a successful skip.
    run('docker', 'buildx', 'imagetools', 'inspect', artifact['image'])
    return artifact


def bundle(directory: Path, version: str, commit: str, channel: str,
           previous: dict | None = None) -> tuple[dict, dict]:
    selected = {'version': version, 'commit': commit, 'channel': channel}
    artifacts = {}
    for name in BUILDS:
        record = json.loads((directory / f'{name}.json').read_text())
        if record['selection'] != selected:
            raise ValueError('image receipts describe different selections')
        artifact = record['artifact']
        validate_artifact(name, artifact, artifact['image'])
        inputs = artifact['inputs']
        if inputs != build_inputs(name, commit, inputs.get('external')):
            raise ValueError('artifact build inputs differ from selected source/recipe')
        fresh = all(artifact[key] == value for key, value in selected.items())
        if not fresh and (not inputs['reusable'] or artifact != (
                (previous or {}).get('artifacts', {}).get(name))):
            raise ValueError('reused artifact lacks exact previous provenance/input proof')
        artifacts[name] = artifact
    compose, manifest = render(yaml.safe_load(Path('docker-compose.yml').read_text()),
                               {n: a['image'] for n, a in artifacts.items()},
                               version, commit, channel)
    manifest['artifacts'] = artifacts
    validate_manifest(manifest)
    return compose, manifest


def publish_image(args, commit: str, previous: dict) -> None:
    name = args.image
    validate_builds(source_model(commit))
    external = {}
    if name == 'signal-bridge':
        run('bash', 'deploy/signal-cli/fetch.sh')
        # The fetch script and Dockerfile both verify the signature. Include the
        # fetched bytes as well, so a replaced signed upstream asset invalidates reuse.
        files = sorted(Path('deploy/signal-cli').glob('signal-cli-*.tar.gz*'))
        if len(files) != 2 or not any(f.name.endswith('.asc') for f in files):
            raise ValueError('expected exactly the verified Signal archive/signature')
        # Keys stay repo-relative so the bytes land where the recipe COPYs them
        # and the receipt names where each verified input went.
        external = {f.as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in files}
    inputs = build_inputs(name, commit, external)
    if (platform := getattr(args, 'platform', AMD64)) != AMD64 and name not in MULTI_ARCH:
        raise ValueError(f'{name} is not published for {platform}')
    artifact = reusable_artifact(name, inputs, previous) if platform == AMD64 else None
    if artifact is None:
        context, dockerfile = BUILDS[name]
        with tempfile.TemporaryDirectory(prefix='nora-release-build-') as temporary:
            root = Path(temporary)
            tree = run('git', 'rev-parse', f'{commit}:' + ('' if context == '.' else context))
            archive = subprocess.check_output(['git', 'archive', tree])  # noqa: S603,S607
            destination = root / context
            destination.mkdir(parents=True, exist_ok=True)
            with tarfile.open(fileobj=io.BytesIO(archive)) as exported:
                exported.extractall(destination, filter='data')
            extra = []
            if name == 'nora':
                run('python3', 'scripts/gen_version_manifest.py')
                stamp = json.loads(Path('nora/version.json').read_text())
                if (stamp['version'], stamp['commit']) != (args.version, commit):
                    raise ValueError('build stamp does not describe the exact release')
                (root / 'nora/version.json').write_text(json.dumps(stamp))
                extra = ['--build-arg', f'NORA_VERSION={args.version}',
                         '--build-arg', f'NORA_GIT_SHA={commit}',
                         '--build-arg', f'NORA_BUILT_AT={stamp["built_at"]}']
            elif name.endswith('-bridge'):
                extra = ['--build-arg', f'NORA_VERSION={args.version}']
            for filename in external:
                (root / context / filename).write_bytes((Path(context) / filename).read_bytes())
            metadata = args.directory.resolve() / f'{name}.metadata.json'
            identity = f'sha-{commit}' if args.channel == 'master' else args.version
            identity += '-arm64' if platform == ARM64 else ''
            # Separate mutable cache manifests from immutable deployment artifacts.
            cache = f'{REGISTRY}{name}:buildcache-{platform.replace("/", "-")}'
            command = [
                'docker', 'buildx', 'build', '--network=host', '--pull',
                '--allow', 'network.host', '--platform', platform, '--push',
                '--cache-from', f'type=registry,ref={cache}',
                '--metadata-file', str(metadata),
                '--label', f'org.opencontainers.image.revision={commit}',
                '--label', f'org.opencontainers.image.version={args.version}',
                '--label', f'org.opencontainers.image.source=https://github.com/{args.repo}',
                *extra, '-f', str(root / dockerfile), '-t', f'{REGISTRY}{name}:{identity}',
                str(root / context)]
            cache_to = ['--cache-to', f'type=registry,ref={cache},mode=max']
            try:
                # A clean Git export, a validated identity and a fixed CLI.
                subprocess.run([*command[:3], *cache_to, *command[3:]], check=True)  # noqa: S603
            except subprocess.CalledProcessError:
                # The registry once refused an image whose layers the cache was writing beside it.
                # The builder still has every layer, so this try only pushes, and pushes alone.
                print(f'{name}: once more, without writing the cache', flush=True)
                metadata.unlink(missing_ok=True)
                subprocess.run(command, check=True)  # noqa: S603 -- the same command
            digest = json.loads(metadata.read_text())['containerimage.digest']
            if not DIGEST.fullmatch(digest):
                raise ValueError('build returned no immutable digest')
            artifact = {'name': name, 'image': f'{REGISTRY}{name}@{digest}',
                        'commit': commit, 'version': args.version, 'channel': args.channel,
                        'inputs': inputs}
    (args.directory / f'{name}.json').write_text(json.dumps({
        'selection': {'commit': commit, 'version': args.version, 'channel': args.channel},
        'artifact': artifact}))


def publish_tags(args, commit: str) -> None:
    """Name every image of a release `:vX.Y.Z`, a reused one too, and `:latest` if GitHub calls the
    release that, with arm64 beside amd64 for MULTI_ARCH. A host uses none of these."""
    images: dict[str, list[str]] = {}
    for name in BUILDS:  # all are read before the first is named
        receipts = [json.loads((args.directory / part / f'{name}.json').read_text())
                    for part in ('', *(['arm64'] * (name in MULTI_ARCH)))]
        if any(one['selection'] != {'commit': commit, 'version': args.version, 'channel': 'release'}
               for one in receipts):
            raise ValueError(f'the receipts of {name} describe another selection')
        images[name] = [one['artifact']['image'] for one in receipts]
    latest = api(args.repo, 'releases/latest')['tag_name'] == args.version
    for name, sources in images.items():
        tags = [f'{REGISTRY}{name}:{tag}' for tag in (args.version, *(['latest'] * latest))]
        run('docker', 'buildx', 'imagetools', 'create', *(f'--tag={tag}' for tag in tags), *sources)
        made = json.loads(run('docker', 'buildx', 'imagetools', 'inspect', '--raw', tags[0]))
        found = {one['platform']['architecture'] for one in made.get('manifests', [])}
        if len(sources) > 1 and not {'amd64', 'arm64'} <= found:
            raise ValueError(f'{tags[0]} lacks an architecture')
        print(*tags, flush=True)


def promote(repo: str, directory: Path) -> None:
    """One fast-forward Git-data commit; neither channel may replace a newer source."""
    manifest = json.loads((directory / 'release.json').read_text())
    require_publisher(repo)
    validate_manifest(manifest)
    # Query refs rather than treating an arbitrary API error as a missing branch.
    refs = api(repo, 'git/matching-refs/heads/deployments')
    heads = [r['object']['sha'] for r in refs if r['ref'] == 'refs/heads/deployments']
    if len(heads) > 1 or (heads and not SHA.fullmatch(heads[0])):
        raise ValueError('invalid deployments branch state')
    parent = heads[0] if heads else manifest['commit']
    if heads:
        previous = api(repo, f'contents/release.json?ref={parent}')
        old = json.loads(base64.b64decode(previous['content']))
        validate_manifest(old, previous=True)
        old_version = validate_identity(old['version'], old['commit'],
                                        old.get('channel', 'release'))
        new_version = validate_identity(manifest['version'], manifest['commit'],
                                        manifest['channel'])
        if (old_version > new_version or (old_version == new_version
                and old.get('channel', 'release') == manifest['channel'] == 'release')):
            raise ValueError('desired state already contains this release or a newer one')
        comparison = api(repo, f'compare/{old["commit"]}...{manifest["commit"]}')
        if not (comparison['status'] == 'ahead'
                and comparison['base_commit']['sha'] == old['commit']
                and comparison['merge_base_commit']['sha'] == old['commit']):
            raise ValueError('desired state selects this source or a newer/divergent source')
    tree = api(repo, 'git/trees', {'tree': [
        {'path': name, 'mode': '100644', 'type': 'blob',
         'content': (directory / name).read_text()}
        for name in ('compose.json', 'release.json')
    ]})
    commit = api(repo, 'git/commits', {
        'message': f'chore(deploy): select {manifest["version"]}',
        'tree': tree['sha'], 'parents': [parent],
    })
    if heads:
        command = ['gh', 'api', f'repos/{repo}/git/refs/heads/deployments',
                   '--method', 'PATCH', '--input', '-']
        subprocess.run(  # noqa: S603 -- fixed gh API command
            command, input=json.dumps({'sha': commit['sha'], 'force': False}),
            text=True, check=True, capture_output=True)
    else:
        api(repo, 'git/refs', {'ref': 'refs/heads/deployments', 'sha': commit['sha']})
    selected = api(repo, 'git/ref/heads/deployments')['object']['sha']
    published = api(repo, f'contents/release.json?ref={selected}')
    if selected != commit['sha'] or json.loads(base64.b64decode(published['content'])) != manifest:
        raise ValueError('desired-state publication readback differs from the selected bundle')
    print(f'Desired state selects {manifest["channel"]} {manifest["version"]} '
          f'source {manifest["commit"]} ({selected}); actual deployment is unverified')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['select', 'build', 'bundle', 'promote', 'tags'])
    parser.add_argument('--tag', '--version', dest='version', default='')
    parser.add_argument('--channel', choices=['release', 'master'], default='release')
    parser.add_argument('--source', default='', help='full pinned source SHA')
    parser.add_argument('--previous-ref', default='', help='pinned previous deployments commit')
    parser.add_argument('--candidate', default='', help='optional assessed current master SHA')
    parser.add_argument('--repo', default=UPSTREAM)
    parser.add_argument('--image', choices=BUILDS)
    parser.add_argument('--platform', choices=[AMD64, ARM64], default=AMD64)
    parser.add_argument('--directory', type=Path, default=Path('release-output'))
    args = parser.parse_args()
    if args.operation == 'select':
        print(json.dumps(select(args.repo, args.channel, args.version, args.candidate)))
        return
    commit = validate_source(args.repo, args.channel, args.version, args.source)
    args.directory.mkdir(parents=True, exist_ok=True)
    if args.operation == 'build':
        if args.image is None:
            parser.error('--image is required for build')
        publish_image(args, commit, previous_manifest(args.repo, args.previous_ref))
    elif args.operation == 'tags':
        publish_tags(args, commit)
    else:
        compose, manifest = bundle(args.directory, args.version, commit, args.channel,
                                   previous_manifest(args.repo, args.previous_ref))
        for name, value in [('compose.json', compose), ('release.json', manifest)]:
            if args.operation == 'bundle':
                (args.directory / name).write_text(json.dumps(value, indent=2) + '\n')
            elif json.loads((args.directory / name).read_text()) != value:
                raise ValueError('promotion bundle differs from the selected source receipts')
        if args.operation == 'promote':
            promote(args.repo, args.directory)


if __name__ == '__main__':
    main()
