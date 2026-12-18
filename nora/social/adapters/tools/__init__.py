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
    return (
        _spec("social_read", social_read),
        _spec("web_search", web_search),
        _spec("web_fetch", web_fetch),
        _spec("social_fetch", social_fetch),
        _spec("social_search", social_search),
    )
