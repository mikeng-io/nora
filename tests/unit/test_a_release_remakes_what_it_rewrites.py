"""Compose compares services and not the words of their inline configs, so the release tells it."""

from __future__ import annotations

from tests.unit.test_release_deployment import images, load, source


def test_a_service_is_made_anew_when_the_words_of_a_file_the_release_writes_into_it_change():
    # Compose compares services, not the content of their inline configs. Seen on 5.8.1: a
    # service went on with the words of the release before and Nora refused to start.
    bundle = load('release_bundle')

    def labels(compose):
        made, _ = bundle.render(compose, images(bundle), 'v6.3.1', 'b' * 40)
        return {name: svc.get('labels', {}).get('io.nora.files') for part in ('ory', 'issuer')
                for name, svc in made[f'x-nora-{part}']['services'].items() if svc.get('configs')}

    before, changed = labels(source()), source()
    changed['x-nora-ory']['configs']['ory-kratos']['content'] += '# one setting more'
    after = labels(changed)

    assert all(before.values())
    assert {'kratos', 'hydra'} <= set(before)
    assert {name for name in before if before[name] != after[name]} == {'kratos'}
