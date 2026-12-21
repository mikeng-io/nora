"""Prove the social_read_v1 eval world serves every declared client and fails closed off-list."""

from __future__ import annotations

from pathlib import Path

from evals.case import load_corpus
from nora.infra.search.exa import ExaSearchProvider
from nora.infra.social.bridge_client import OpenCliBridgeClient
from nora.infra.social.instagram_client import InstagramSocialClient
from nora.infra.vision.preprocess import download_media

CORPUS = Path(__file__).resolve().parents[3] / "evals/corpora/social_read_v1.yaml"


def _social_read_cases():
    return {
        case.id: case
        for case in load_corpus(
            CORPUS, trigger="nora", identity_path=None, resolve_identity=False,
        ).cases
    }


async def test_social_read_world_serves_every_declared_client_and_refuses_off_list():
    cases = _social_read_cases()
    assert len(cases) == 15
    world = next(iter(cases.values())).world.http

    async with world.open("sqlite://") as env:
        bridge = OpenCliBridgeClient(bridge_url=env.urls["social.bridge_url"])
        x_read = await bridge.read(platform="x", what="search", target="ferry timetables", limit=5)
        li_read = await bridge.read(
            platform="linkedin", what="profile", target="synth-pr2-person", limit=5,
        )

        ig = InstagramSocialClient(base_url="http://instagram-bridge:18082")
        found = await ig.igid_for_username(username="synth.example")
        search = await ig.read(platform="instagram", what="search", target="Synth Example", limit=5)
        profile = await ig.read(platform="instagram", what="profile", target=found.igid, limit=5)
        posts = await ig.read(platform="instagram", what="posts", target=found.igid, limit=5)
        story = await ig.read(platform="instagram", what="story", target=found.igid, limit=5)
        reel = await ig.read(platform="instagram", what="post", target="SynthReel02", limit=5)
        frame, media_type = await download_media(
            "https://scontent.cdninstagram.com/v/t51/synth-reel-02.jpg"
        )

        exa = ExaSearchProvider(api_key="generated")
        web_search = await exa.search(query="book fair")
        web_fetch = await exa.fetch(url="https://example.org/article")
        off_list = await download_media("https://unlisted.example.test/not-declared.png")

    assert x_read["status"] == "ok"
    assert li_read["status"] == "ok"
    assert found.status == "found" and found.igid == "9000001"
    assert search["status"] == "ok"
    assert profile["status"] == "ok"
    assert posts["status"] == "ok"
    assert story["status"] == "nothing_found"
    assert reel["status"] == "ok"
    assert frame.startswith(b"\x89PNG") and media_type == "image/png"
    assert web_search["status"] == "ok" and len(web_search["results"]) == 1
    assert web_fetch["status"] == "ok"
    assert off_list == (b"", "")
