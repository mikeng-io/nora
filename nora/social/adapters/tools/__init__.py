from __future__ import annotations

from nora.agent.toolkit.spec import _spec
from nora.infra.social.policy import LiveReadBudget


def build(deps):
    from .live import _make_social_fetch, _make_social_search
    from .stream import _make_social_read
    from .web import _make_web_fetch, _make_web_search

    budget = deps.social_budget or LiveReadBudget()
    social_fetch = _make_social_fetch(deps, budget)
    social_search = _make_social_search(deps, budget)
    social_read = _make_social_read(deps)
    web_search = _make_web_search(deps)
    web_fetch = _make_web_fetch(deps)
    from .actions import _make_social_engage, _make_social_publish, _make_social_relation

    social_engage = _make_social_engage(deps)
    social_relation = _make_social_relation(deps)
    social_publish = _make_social_publish(deps)
    return (
        _spec("social_read", social_read),
        _spec("web_search", web_search),
        _spec("web_fetch", web_fetch),
        _spec("social_fetch", social_fetch),
        _spec("social_search", social_search),
        _spec("social_engage", social_engage),
        _spec("social_relation", social_relation),
        _spec("social_publish", social_publish),
    )
