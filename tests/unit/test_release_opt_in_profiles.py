"""A Compose service behind an opt-in profile is released like any built image, so its pinned
digest is ready, but the host deploy never pulls, starts or requires it: naming a profiled
service to `docker compose up` would start it, and the operator opts in with its profile."""

from __future__ import annotations

import copy
import importlib.util
import json
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _release():
    bundle = _load('release_bundle')
    compose = yaml.safe_load((ROOT / 'docker-compose.yml').read_text())
    images = {n: f'ghcr.io/mikeng-io/nora-{n}@sha256:' + 'a' * 64 for n in bundle.BUILDS}
    return bundle, *bundle.render(compose, images, 'v6.3.1', 'b' * 40)


def test_the_face_recogniser_is_released_and_opt_in_by_profile():
    bundle, compose, manifest = _release()
    service = compose['services']['face-recogniser']
    assert service['profiles'] == ['face-recogniser']
    assert '@sha256:' in service['image'] and 'build' not in service
    assert 'face-recogniser' not in manifest['services']
    # The wrapper starts the portal's image and no profile does; Telegram's is in no host's model.
    assert {
        name for name, svc in compose['services'].items()
        if svc.get('profiles') and name in bundle.BUILDS} == (
            bundle.OPT_IN - {'portal', *bundle.OVERLAYS})
    bundle.validate_manifest(manifest)
    resources = tomllib.loads((ROOT / 'deploy/komodo/resources.example.toml').read_text())
    assert 'face-recogniser' in resources['stack'][0]['config']['ignore_services']


def test_the_deploy_never_names_an_opt_in_service(tmp_path, monkeypatch):
    _, compose, manifest = _release()
    wrapper = _load('komodo_deploy')
    (tmp_path / 'config.toml').write_text('[example]\nenabled=true\n')
    (tmp_path / 'secret.toml').write_text('[credentials]\nSENTRY_DSN="synthetic"\n')
    verified = []
    (tmp_path / 'verify-deploy.py').write_text(
        'import json, pathlib\n'
        'def clear_unstarted(*_): pass\n'
        'def containers_for_services(project, services):\n    return []\n'
        'def verify_services(project, images, *, baseline):\n'
        f'    pathlib.Path({str(tmp_path / "verified.json")!r}).write_text('
        'json.dumps(sorted(images)))\n')
    commands = []

    def execute(command, *, stage, output=False):
        commands.append(command)
        if command[:2] == ['docker', 'compose'] and 'config' in command:
            resolved = copy.deepcopy(compose)
            resolved['name'] = 'nora'
            resolved['services']['stt'].update(mem_limit=8 * 1024**3, memswap_limit=8 * 1024**3)
            resolved['services']['nora']['volumes'] = [
                {'target': '/app/config.toml', 'source': str(tmp_path / 'config.toml')}]
            return json.dumps(resolved)
        if 'exec' in command:
            return json.dumps({'version': manifest['version'], 'commit': manifest['commit']})
        return ''

    monkeypatch.setattr(wrapper, '__file__', str(tmp_path / 'komodo_deploy.py'))
    monkeypatch.setattr(wrapper, 'run', execute)
    wrapper.apply_release(['docker', 'compose'], manifest, tmp_path, 'nora')
    verified = json.loads((tmp_path / 'verified.json').read_text())
    pulled_or_started = [c for c in commands if 'pull' in c or 'up' in c]
    assert pulled_or_started and all('nora' in c for c in pulled_or_started)  # positive control
    assert not any('face-recogniser' in c for c in commands)
    assert 'nora' in verified and 'face-recogniser' not in verified
