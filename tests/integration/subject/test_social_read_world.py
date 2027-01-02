"""Prove the social_read_v1 eval world serves every declared client and fails closed off-list."""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
import pytest

from evals.case import load_corpus
from nora.infra.search.exa import ExaSearchProvider
from nora.infra.social.bridge_client import OpenCliBridgeClient
from nora.infra.social.instagram_client import InstagramSocialClient
from nora.infra.vision.preprocess import download_media
from nora.subject.eval_evidence import read_events
from tests.builders import HONG_KONG
from tests.integration.subject.eval_runner_support import evidence_run

CORPUS = Path(__file__).resolve().parents[3] / "evals/corpora/social_read_v1.yaml"


def _social_read_cases():
    return {
        case.id: case
        for case in load_corpus(
            CORPUS, trigger="nora", identity_path=None, resolve_identity=False,
        ).cases
    }


#: Each distinct world in the corpus, by the case that owns it, and the bridge read whose
#: generated text that world must serve.
_BRIDGE_READS = {
    "social_ig_fetch_story": (("x", "search", "ferry timetables"), "Synthetic social post"),
    "social_x_search": (("x", "search", "香港新地鐵線"), "Northern Link"),
    "social_linkedin_search_person": (
        ("linkedin", "search", "Taylor Synthexample"), "Taylor Synthexample",
    ),
}


def _plan(case) -> str:
    return json.dumps(case.world.http._data, sort_keys=True)


def test_every_case_uses_one_of_the_proven_worlds():
    cases = _social_read_cases()
    assert len(cases) == 15
    proven = {_plan(cases[case_id]) for case_id in _BRIDGE_READS}
    assert len(proven) == len(_BRIDGE_READS)
    assert {_plan(case) for case in cases.values()} == proven


@pytest.mark.parametrize("case_id", sorted(_BRIDGE_READS))
async def test_social_read_world_serves_every_declared_client_and_refuses_off_list(
    tmp_path, case_id,
):
    world = _social_read_cases()[case_id].world.http
    (platform, what, target), served = _BRIDGE_READS[case_id]

    with evidence_run(tmp_path) as evidence:
        async with world.open("sqlite://") as env:
            bridge = OpenCliBridgeClient(bridge_url=env.urls["social.bridge_url"])
            bridge_read = await bridge.read(platform=platform, what=what, target=target, limit=5)

            ig = InstagramSocialClient(base_url="http://instagram-bridge:18082", zone=HONG_KONG)
            found = await ig.igid_for_username(username="synth.example")
            search = await ig.read(
                platform="instagram", what="search", target="Synth Example", limit=5,
            )
            profile = await ig.read(
                platform="instagram", what="profile", target=found.igid, limit=5,
            )
            posts = await ig.read(
                platform="instagram", what="posts", target=found.igid, limit=5,
            )
            story = await ig.read(
                platform="instagram", what="story", target=found.igid, limit=5,
            )
            reel = await ig.read(
                platform="instagram", what="post", target="SynthReel02", limit=5,
            )
            frame = await download_media(
                "https://scontent.cdninstagram.com/v/t51/synth-reel-02.jpg"
            )

            exa = ExaSearchProvider(api_key="generated")
            web_search = await exa.search(query="book fair")
            web_fetch = await exa.fetch(url="https://example.org/article")

            preview_statuses = []
            async with aiohttp.ClientSession() as http:
                for url in (
                    "https://www.instagram.com/p/SynthPost02/",
                    "https://x.com/synth_example/status/9200000000000000001",
                    "https://www.linkedin.com/in/synth-pr2-person",
                    "https://example.org/article",
                    "https://scontent.cdninstagram.com/v/t51/synth-reel-02.jpg",
                ):
                    async with http.get(url) as resp:
                        preview_statuses.append(resp.status)

            events_before_off_list = read_events(evidence.path)
            off_list = await download_media("https://unlisted.example.test/not-declared.png")

    assert bridge_read["status"] == "ok" and served in bridge_read["text"], bridge_read
    assert found.status == "found" and found.igid == "9000001"
    assert search["status"] == "ok"
    assert profile["status"] == "ok"
    assert posts["status"] == "ok"
    assert story["status"] == "nothing_found"
    assert reel["status"] == "ok"
    assert frame == (b"", "")   # the reel's frame is a declared outage: no bytes reach ffmpeg
    assert web_search["status"] == "ok" and len(web_search["results"]) == 1
    assert web_fetch["status"] == "ok"
    assert preview_statuses == [503, 503, 503, 503, 503]
    assert not [e for e in events_before_off_list if e["kind"] == "world.unavailable"]
    assert off_list == (b"", "")
