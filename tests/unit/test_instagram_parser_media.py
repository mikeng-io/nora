from __future__ import annotations

from nora.domain.media import body_with_handles, label_for, placeholders_in
from nora.domain.models import EditTarget
from nora.platform.instagram.parser import parse_event
from tests.unit.test_instagram_parser import (
    FAMILY,
    FIRST_SENTENCE,
    FLAG,
    LONG_CAPTION,
    NORA_FBID,
    OWNER_IGID,
    POST_LINK,
    POST_URL,
    REEL_URL,
    ROOM,
    SENDER_FBID,
    STORY_PK,
    STORY_URL,
    UNLINKED_STORY_URL,
    ZWJ,
    _caption_of,
    _event,
    _shared,
)


def test_an_animated_sticker_is_fetchable_by_the_same_token_shape():
    """Unlike a Discord sticker, whose url is DERIVED from an id, an Instagram
    animated image is a url like any other attachment — so there is no second
    token shape and no branch in the fetcher."""
    msg = parse_event(_event(text="", media={
        "kind": "animated", "url": "https://external.fhkg3-1.fna.fbcdn.net/x.mp4",
    }))

    assert msg is not None
    assert msg.media[0].sticker is True
    url = "https://external.fhkg3-1.fna.fbcdn.net/x.mp4"
    assert msg.media[0].fetch_token == f"attachment:{url}"

def test_a_media_object_with_no_kind_is_not_invented_into_one():
    msg = parse_event(_event(text="hi", media={"url": "https://cdn/x"}))

    assert msg is not None
    assert msg.body == "hi"
    assert msg.media == ()

def test_the_bridges_is_group_field_is_HONOURED_when_present():
    """The wire carries no group/DM discriminator today. When it grows one,
    this parser already reads it — there is no second place to change."""
    assert parse_event(_event(is_group=False)).conversation_type == "dm"
    assert parse_event(_event(is_group=True)).conversation_type == "group"

def test_a_shared_reel_is_no_longer_dropped():
    """The whole point. Without `shared`, this event has no text and no media and would leave
    through the "neither text nor media" line as if nothing had been said."""
    msg = parse_event(_event(
        text="",
        shared={
            "author": "someaccount",
            "caption": "the caption as its author wrote it",
            "target_url": "https://www.instagram.com/reel/ABC123/",
        },
    ))

    assert msg is not None, "a shared reel with no covering text was dropped"
    assert msg.body == (
        "[shared reel by @someaccount https://www.instagram.com/reel/ABC123/"
        " — the caption as its author wrote it]"
    )

def test_the_sharers_words_come_before_the_shared_post():
    """In the order they happened: somebody typed something, about a post,
    which carries a thumbnail. The placeholder run must stay TRAILING, because
    `body_with_handles` rewrites it in place once custody has the bytes."""
    url = "https://cdn.example/thumb.jpg"
    msg = parse_event(_event(
        text="look at this",
        shared={"author": "someaccount", "caption": "the caption"},
        media={"kind": "image", "url": url},
    ))

    assert msg is not None
    assert msg.body == "look at this [shared post by @someaccount — the caption] [cover image]"
    # The thumbnail is fetchable, which is what makes the middle depth possible
    # at all: she can say what the reel looks like without fetching the video.
    assert msg.media[0].fetch_token == f"attachment:{url}"

def test_the_shared_author_is_not_the_sender():
    """`sender` shared it; `shared.author` posted it. They are different people
    and the body has to keep them apart — a line that blurred them would
    attribute a stranger's reel to a member of the room."""
    msg = parse_event(_event(
        text="",
        shared={"author": "a_stranger", "caption": "not mine"},
    ))

    assert msg is not None
    assert msg.sender_id == SENDER_FBID
    assert "a_stranger" in msg.body
    assert SENDER_FBID not in msg.body

def test_a_shared_post_renders_with_whatever_half_it_has():
    """XMA is unmeasured, so every partial shape has to produce a sentence
    rather than an exception or an empty body."""
    cases = {
        "[shared post by @someaccount]": {"author": "someaccount"},
        "[shared post — just words]": {"caption": "just words"},
        # `title` is sometimes the only text present; the library declares both
        # and no probe has shown which a live delta populates.
        "[shared post — a title]": {"title": "a title"},
        # Something WAS shared. Silence is what this function exists to end.
        "[shared post]": {"author": "", "caption": ""},
    }
    for want, shared in cases.items():
        msg = parse_event(_event(text="", shared=shared))
        assert msg is not None, f"dropped for {shared}"
        assert msg.body == want, f"{shared} rendered {msg.body!r}"

def test_a_message_with_no_shared_object_is_unchanged():
    """Every non-XMA message must keep exactly the body it had. A renderer that
    leaked an empty marker into ordinary traffic would be worse than the bug it
    replaced, because it would fire on every message rather than on reels."""
    for shared in (None, "", [], {}, 0):
        msg = parse_event(_event(text="hello", shared=shared))
        assert msg is not None
        assert msg.body == "hello", f"shared={shared!r} changed an ordinary body"

def test_each_kind_is_labelled_from_the_url_path():
    """The live shape: no caption, one typename for every kind. A story must not render as «shared
    post», which would tell the room something untrue about what had been shared."""
    cases = {
        REEL_URL: "[shared reel by @some.account https://www.instagram.com/reel/SynthReel01/]",
        STORY_URL: (
            "[shared story by @some.account "
            f"https://www.instagram.com/stories/some.account/{STORY_PK}/]"
        ),
        POST_URL: "[shared post by @some.account https://www.instagram.com/p/SynthPost_2/]",
        # `/reels/` is the plural spelling Instagram also serves; the link is
        # rebuilt on the singular form.
        "https://www.instagram.com/reels/SynthReel01/":
            "[shared reel by @some.account https://www.instagram.com/reel/SynthReel01/]",
    }
    for url, want in cases.items():
        msg = parse_event(_event(text="", shared=_shared(url)))
        assert msg is not None
        assert msg.body == want, f"{url} rendered {msg.body!r}"

def test_the_link_carries_no_query_string():
    """The query is tracking flags and ids. None of it reaches the body: not a
    parameter name, not a value, not the `?` that would start one."""
    for url in (REEL_URL, STORY_URL, POST_URL):
        body = parse_event(_event(text="", shared=_shared(url))).body
        assert "?" not in body, body
        assert "utm_source" not in body
        assert "halc_post_trigger_flags" not in body
        assert "5151515151" not in body, "reel_id / id leaked from the query"
        # Positive control: the link IS there, so the absence above is the
        # query being dropped and not the whole link.
        assert "https://www.instagram.com/" in body

def test_the_story_owners_igid_never_reaches_the_body():
    """. `reel_owner_id` is the owner's igid, and the story url is the one
    shape that carries it."""
    msg = parse_event(_event(text="", shared=_shared(STORY_URL),
                             media={"kind": "image", "url": "https://cdn.example/t.jpg"}))

    assert msg is not None
    assert OWNER_IGID not in msg.body
    assert "reel_owner_id" not in msg.body
    # Positive control: the story IS rendered, with its own pk, so the absence
    # above is the query being dropped and not the link being dropped.
    assert f"/stories/some.account/{STORY_PK}/" in msg.body

def test_a_url_that_fails_validation_leaves_no_link_at_all():
    """Anything outside the strict shape leaves the link OUT, never a raw one:
    a host that is not Instagram, a segment outside its charset, a port,
    credentials, an unknown path. The kind still comes from the path shape."""
    reel = "[shared reel by @some.account]"
    story = "[shared story by @some.account]"
    post = "[shared post by @some.account]"
    userinfo = "synthetic-user:synthetic-password"
    cases = {
        "https://evil.example/reel/SynthReel01/": reel,
        "https://www.instagram.com/reel/bad%20code/": reel,
        "https://www.instagram.com/reel/bad.code/": reel,
        "https://www.instagram.com:8443/reel/SynthReel01/": reel,
        f"https://{userinfo}@www.instagram.com/reel/SynthReel01/": reel,
        "javascript://www.instagram.com/reel/SynthReel01/": reel,
        "https://www.instagram.com/stories/some.account/notdigits": story,
        "https://www.instagram.com/stories/bad/user/name/1": post,
        # A story-ring path and a highlight (the shared link module knows both for `social_fetch`;
        # neither renders a link).
        "https://www.instagram.com/stories/some.account/": post,
        "https://www.instagram.com/stories/highlights/17800000000000001/": story,
        "https://www.instagram.com/explore/": post,
        "https://www.instagram.com/reel/SynthReel01/extra/": post,
        "/reel/SynthReel01/": reel,
        "not a url at all": post,
        "": post,
        12345: post,
        # Hostile shapes, pinned. A suffix that only LOOKS like the host:
        "https://www.instagram.com.evil.x/reel/SynthReel01/": reel,
        # Real Instagram hosts that are not the two this renders, and a
        # trailing-dot FQDN spelling of an allowed one: exact match only.
        "https://m.instagram.com/reel/SynthReel01/": reel,
        "https://instagr.am/reel/SynthReel01/": reel,
        "https://www.instagram.com./reel/SynthReel01/": reel,
        # `;params` inside a segment is outside the shortcode charset.
        "https://www.instagram.com/reel/SynthReel01;params/": reel,
        # A backslash before `@`: a browser reads it as a path separator and
        # lands on the first host, urlsplit reads it as userinfo. Either
        # reading is refused.
        "https://evil.example\\@www.instagram.com/reel/SynthReel01/": reel,
        "https://www.instagram.com\\@evil.example/reel/SynthReel01/": reel,
        # A Cyrillic small letter i (U+0456) in place of the Latin one.
        "https://www.\u0456nstagram.com/reel/SynthReel01/": reel,
        # Full-width segments: a lookalike shortcode, a lookalike story pk,
        # and a lookalike `reel` that is no known path at all.
        "https://www.instagram.com/reel/\uff33\uff59\uff4e\uff54\uff48/": reel,
        f"https://www.instagram.com/stories/some.account/\uff13{STORY_PK}": story,
        "https://www.instagram.com/\uff52\uff45\uff45\uff4c/SynthReel01/": post,
    }
    for url, want in cases.items():
        body = parse_event(_event(text="", shared=_shared(url))).body
        assert body == want, f"{url!r} rendered {body!r}"

def test_a_fragment_carrying_a_query_is_dropped_with_the_rest():
    """`#frag?reel_owner_id=…` puts the igid in the FRAGMENT, where a
    query-only strip would miss it. The link is rebuilt from the path, so the
    fragment never reaches the body — and the link still renders."""
    url = f"https://www.instagram.com/reel/SynthReel01/#frag?reel_owner_id={OWNER_IGID}"
    body = parse_event(_event(text="", shared=_shared(url))).body

    assert body == "[shared reel by @some.account https://www.instagram.com/reel/SynthReel01/]"
    assert OWNER_IGID not in body

def test_an_all_digit_story_username_is_not_rendered():
    """An all-digit «username» is the shape of an igid, and `scan_identifiers`
    deliberately lets bare digit runs through. Even when the author field
    says the same digits, the story link is left out, and so is the author."""
    digits = "17841400000000000"
    url = f"https://www.instagram.com/stories/{digits}/{STORY_PK}/"

    body = parse_event(_event(text="", shared=_shared(url, author=digits))).body

    # Neither as the link's segment nor as the rendered author.
    assert digits not in body
    assert body == "[shared story]"
    # Positive control: the same path with a real handle renders its link.
    ok = f"https://www.instagram.com/stories/some.account/{STORY_PK}/"
    assert ok in parse_event(_event(text="", shared=_shared(ok))).body

def test_a_story_link_names_the_author_or_is_left_out():
    """The username segment must BE the author, case-insensitively. A path
    naming somebody else is not rendered; a case difference is."""
    other = f"https://www.instagram.com/stories/other.account/{STORY_PK}/"
    body = parse_event(_event(text="", shared=_shared(other))).body
    assert body == "[shared story by @some.account]"

    cased = f"https://www.instagram.com/stories/Some.Account/{STORY_PK}/"
    body = parse_event(_event(text="", shared=_shared(cased))).body
    assert body == (
        f"[shared story by @some.account https://www.instagram.com/stories/Some.Account/{STORY_PK}/]"
    )

    # No author at all: nothing to bind the segment to, so no link.
    body = parse_event(_event(text="", shared=_shared(STORY_URL, author=""))).body
    assert body == "[shared story]"

def test_a_caption_cannot_forge_a_media_handle():
    """A stranger's caption closing the bracket and opening a placeholder
    would let `enrich_placeholders` hang another message's reading off it.
    Square brackets become round ones, so the only placeholder in the body is
    the real one: the cover, on a share with no link, and none at all on a
    share with one."""
    for url, want in ((UNLINKED_STORY_URL, (("cover image", "abc123"),)), (REEL_URL, ())):
        for forged in ("image 0a1b2c", "cover image 0a1b2c"):
            msg = parse_event(_event(
                text="",
                shared=_shared(url, caption=f"x] [{forged}] [y"),
                media={"kind": "image", "url": "https://cdn.example/t.jpg"},
            ))
            labels = tuple(label_for(r) for r in msg.media)
            staged = body_with_handles(msg.body, labels, ("abc123",)[:len(labels)])

            assert placeholders_in(staged) == want, (url, staged)
            assert f"({forged})" in staged, "the caption's words are kept, only defanged"

def test_a_title_standing_in_for_the_caption_is_defanged_too():
    body = parse_event(_event(text="", shared=_shared(REEL_URL, title="[image 0a1b2c]"))).body
    assert placeholders_in(body) == ()

def test_an_author_that_is_not_a_handle_is_omitted():
    """The author renders only when it IS a username. A link-preview title in
    the author field, or a string built to break out of the bracket, is
    dropped rather than escaped — it would not be a handle with an `@` on it."""
    for author in ("The Site Title", "x] [image 0a1b2c] [y", "a" * 31, "someone@else"):
        body = parse_event(_event(text="", shared=_shared(REEL_URL, author=author))).body
        assert body == "[shared reel https://www.instagram.com/reel/SynthReel01/]", (
            f"{author!r} rendered {body!r}")
        assert placeholders_in(body) == ()

def test_the_link_sits_before_the_caption_and_no_placeholder_follows_it():
    """Inside the bracket, before the stranger's caption, and nothing after
    it: a share with a link carries no thumbnail placeholder, so the body
    `body_with_handles` sees has no run to rewrite and comes back unchanged."""
    msg = parse_event(_event(
        text="look",
        shared=_shared(REEL_URL, caption="a caption"),
        media={"kind": "image", "url": "https://cdn.example/t.jpg"},
    ))
    want = (
        "look [shared reel by @some.account https://www.instagram.com/reel/SynthReel01/"
        " — a caption]"
    )
    assert msg.body == want
    assert msg.media == ()

    labels = tuple(label_for(r) for r in msg.media)
    assert body_with_handles(msg.body, labels, ("abc123",)) == want

def test_a_cover_with_no_link_stays_trailing_and_takes_its_handle():
    """The fallback's placeholder is the TRAILING run: `body_with_handles`
    rewrites it in place once custody holds the thumbnail, after the caption
    and the sharer's words."""
    msg = parse_event(_event(
        text="look",
        shared=_shared(UNLINKED_STORY_URL, caption="a caption"),
        media={"kind": "image", "url": "https://cdn.example/t.jpg"},
    ))
    assert msg.body == "look [shared story by @some.account — a caption] [cover image]"

    labels = tuple(label_for(r) for r in msg.media)
    rewritten = body_with_handles(msg.body, labels, ("abc123",))

    assert rewritten == "look [shared story by @some.account — a caption] [cover image abc123]"

def test_an_author_already_spelled_with_an_at_gets_exactly_one():
    body = parse_event(_event(text="", shared=_shared(REEL_URL, author="@some.account"))).body
    assert body.startswith("[shared reel by @some.account ")

def test_an_empty_shared_object_is_still_nothing():
    """`{}` is indistinguishable from no share, so it renders nothing and marks
    no media on-demand — the ordinary-message path, unchanged."""
    msg = parse_event(_event(text="hello", shared={},
                             media={"kind": "image", "url": "https://cdn.example/p.jpg"}))
    assert msg.body == "hello [image]"
    assert msg.media[0].on_demand is False

def test_a_shared_items_thumbnail_is_marked_on_demand():
    """The media on a shared item with no link is its PREVIEW. Custody keeps
    it — the token is still the CDN url — but the ingest read must not run
    on it."""
    url = "https://cdn.example/thumb.jpg"
    msg = parse_event(_event(text="", shared=_shared(UNLINKED_STORY_URL),
                             media={"kind": "image", "url": url}))

    assert msg.media[0].on_demand is True
    assert msg.media[0].fetch_token == f"attachment:{url}"

def test_a_linked_share_renders_no_handle_for_a_reel_or_a_post():
    thumb = {"kind": "image", "url": "https://cdn.example/thumb.jpg"}
    cases = {
        REEL_URL: "[shared reel by @some.account https://www.instagram.com/reel/SynthReel01/]",
        POST_URL: "[shared post by @some.account https://www.instagram.com/p/SynthPost_2/]",
    }
    for url, line in cases.items():
        for text, want in (("", line), ("what is this", f"what is this {line}")):
            msg = parse_event(_event(text=text, shared=_shared(url), media=thumb))
            assert msg is not None
            assert msg.body == want, f"{url} rendered {msg.body!r}"
            # No MediaRef at all, so nothing downstream (custody, the join,
            # `media_fetch`) can reference a handle the body does not carry.
            assert msg.media == (), f"{url} kept its thumbnail"
            assert placeholders_in(msg.body) == ()
            assert "[cover image" not in msg.body and "[image" not in msg.body

def test_a_linked_story_share_keeps_its_cover():
    """A story is the exception."""
    thumb = {"kind": "image", "url": "https://cdn.example/thumb.jpg"}
    msg = parse_event(_event(text="", shared=_shared(STORY_URL), media=thumb))

    assert msg.body == (
        "[shared story by @some.account "
        f"https://www.instagram.com/stories/some.account/{STORY_PK}/] [cover image]"
    )
    (ref,) = msg.media
    assert ref.on_demand is True
    assert label_for(ref) == "cover image"
    assert body_with_handles(msg.body, ("cover image",), ("abc123",)).endswith(
        "[cover image abc123]"
    )

    reel = parse_event(_event(text="", shared=_shared(REEL_URL), media=thumb))
    assert reel.media == ()
    assert "[cover image" not in reel.body

def test_a_share_with_no_valid_link_keeps_its_cover():
    """The fallback: no link in the line (none sent, one that failed
    validation, a story naming somebody other than the author), so the cover
    is all there is and the placeholder, on-demand flag and role stand."""
    thumb = {"kind": "image", "url": "https://cdn.example/thumb.jpg"}
    cases = {
        None: "[shared post by @some.account] [cover image]",
        "": "[shared post by @some.account] [cover image]",
        "https://evil.example/reel/SynthReel01/": "[shared reel by @some.account] [cover image]",
        UNLINKED_STORY_URL: "[shared story by @some.account] [cover image]",
    }
    for url, want in cases.items():
        msg = parse_event(_event(text="", shared=_shared(url), media=thumb))
        assert msg is not None
        assert msg.body == want, f"{url!r} rendered {msg.body!r}"
        (ref,) = msg.media
        assert ref.on_demand is True
        assert label_for(ref) == "cover image"

def test_a_photo_somebody_sends_directly_is_not_on_demand():
    """The positive control: a direct photo is read at ingest."""
    msg = parse_event(_event(text="", media={"kind": "image", "url": "https://cdn.example/p.jpg"}))
    assert msg.media[0].on_demand is False

def test_a_long_shared_caption_becomes_its_first_sentence_and_an_ellipsis():
    """The live shape: a linked post, and the line carries one sentence rather than a thousand
    characters."""
    assert len(LONG_CAPTION) > 900
    msg = parse_event(_event(text="what do u see", shared=_shared(POST_URL, caption=LONG_CAPTION)))

    assert msg.body == (
        f"what do u see [shared post by @some.account {POST_LINK} — {FIRST_SENTENCE}…]"
    )
    assert "Book ahead" not in msg.body

def test_the_sentence_rule_reads_english_cantonese_and_emoji():
    """A Latin stop ends a sentence only before a space or the end, so a dot
    inside `3.5` or a domain does not cut one; a Chinese stop ends it where
    it stands; a newline ends it too; emoji never do. Each excerpt holds at
    least 40 letters and digits, so a short first sentence takes the next."""
    cases = {
        "Sunset at the pier tonight. Tickets on sale now, link in bio! See you there?":
            "Sunset at the pier tonight. Tickets on sale now, link in bio!…",
        # The in-word dots come AFTER 40 letters, where the excerpt could stop.
        "Doors open at the harbour kitchen from noon and the show starts in 3.5 hours. Go.":
            "Doors open at the harbour kitchen from noon and the show starts in 3.5 hours.…",
        "Doors open at the harbour kitchen from noon, with tickets at example.com today. Go.":
            "Doors open at the harbour kitchen from noon, with tickets at example.com today.…",
        "今日我哋一班朋友去咗西貢海邊影相，天氣好好，海水好清，大家都玩得好開心，食咗好多海鮮先返屋企。聽日再講。":
            "今日我哋一班朋友去咗西貢海邊影相，天氣好好，海水好清，大家都玩得好開心，食咗好多海鮮先返屋企。…",
        "「呢間餐廳係我今年食過最好食嘅，每一碟都好有心思，價錢又唔貴，服務又好，一定要同屋企人再嚟。」佢咁講。下次見。":
            "「呢間餐廳係我今年食過最好食嘅，每一碟都好有心思，價錢又唔貴，服務又好，一定要同屋企人再嚟。」…",
        "Best night ever at the harbour with all of you lovely people 🎉🎉\nThanks to everyone 💛":
            "Best night ever at the harbour with all of you lovely people 🎉🎉…",
        "So good, the whole team worked all night to get this ready for you! 😍 More soon.":
            "So good, the whole team worked all night to get this ready for you!…",
    }
    for caption, want in cases.items():
        assert _caption_of(caption) == want, caption

def test_an_excerpt_runs_past_a_stop_that_ends_no_real_sentence():
    """`Mr.`, `U.S.`, `e.g.`, `1.` and `Step 1.` end with a stop and say
    nothing; so does a first line of emoji, hashtags, mentions or one brand
    word. None of them counts toward the 40 letters, so the excerpt runs on
    to the next sentence end."""
    body = "Our autumn menu starts this Friday at the harbour kitchen."
    cases = {
        "Mr. Smith opened the new bakery on Main Street today. Come by for a croissant.":
            "Mr. Smith opened the new bakery on Main Street today.…",
        "U.S. travellers need a visa for this trip starting next month. Details below.":
            "U.S. travellers need a visa for this trip starting next month.…",
        "e.g. bring a jacket because the evening wind by the harbour is cold. Also snacks.":
            "e.g. bring a jacket because the evening wind by the harbour is cold.…",
        "1. Preheat the oven to two hundred degrees for twenty minutes. 2. Mix the flour.":
            "1. Preheat the oven to two hundred degrees for twenty minutes.…",
        "Step 1. Mix the flour and the sugar together in a large bowl. Step 2. Bake it.":
            "Step 1. Mix the flour and the sugar together in a large bowl.…",
        f"🎉🎉🎉\n{body} More below.": f"🎉🎉🎉\n{body}…",
        # Over 40 letters of tags and mentions, and still no text.
        f"#newmenu #autumnflavours #harbourkitchen #foodiesofhongkong\n{body} More below.":
            f"#newmenu #autumnflavours #harbourkitchen #foodiesofhongkong\n{body}…",
        f"@harbour.kitchen.chef @another.harbour.chef\n{body} More below.":
            f"@harbour.kitchen.chef @another.harbour.chef\n{body}…",
        f"HARBOURKITCHEN\n{body} More below.": f"HARBOURKITCHEN\n{body}…",
    }
    for caption, want in cases.items():
        assert _caption_of(caption) == want, caption

def test_a_caption_with_too_little_text_to_cut_is_left_whole():
    """Short sentences that never add up to 40 letters are the whole caption,
    so nothing was left out and there is no `…`."""
    for caption in (
        "Did you see it?! Unreal. More tomorrow.",
        "好正呀！下次再嚟",
        "Best night ever 🎉🎉\nThanks to everyone who came 💛",
    ):
        assert _caption_of(caption) == caption, caption

def test_one_short_sentence_is_left_exactly_as_written():
    """Nothing was left out, so there is no `…` to claim there was."""
    for caption in (
        "Sunset at the pier tonight.",
        "no punctuation at all",
        "What a view!",
        "今日好開心！",
        "收工 🎉",
        "! a mark at the very start ends no sentence",
    ):
        got = _caption_of(caption)
        assert got == caption, caption
        assert "…" not in got

def test_an_excerpt_never_ends_in_two_ellipses():
    """A sentence that already trails off with `...` or `…` loses it before
    the one `…` that marks the cut."""
    lead = "The best part of the whole video is at the very end, wait for it"
    for mark, rest in (("...", " Then more text here."), ("…", "\nThen more text here.")):
        assert _caption_of(lead + mark + rest) == lead + "…", mark

def test_one_very_long_sentence_is_capped_at_a_word_boundary():
    """A sentence with no stop in it still gets cut: at the last space
    inside the cap, then `…`. The kept part is a prefix of the caption that
    ends on a whole word."""
    words = " ".join(f"word{i}" for i in range(80))
    got = _caption_of(words)

    assert got.endswith("…")
    kept = got[:-1]
    assert 80 <= len(kept) <= 160
    assert words.startswith(kept)
    assert words[len(kept)] == " ", "cut inside a word"

def test_a_long_sentence_with_no_spaces_is_capped_at_the_limit():
    """Chinese puts no space between words, so there is no boundary to find
    and the cap itself is the cut."""
    assert _caption_of("好" * 300) == "好" * 160 + "…"

def test_an_early_space_does_not_throw_the_rest_away():
    """Mixed English and Chinese, or emoji then Chinese: the only space may
    sit in the first few characters. Cutting there would keep a word or an
    emoji of a 200 character caption, so a space in the first half of the
    limit is ignored and the cut is at the limit."""
    assert _caption_of("新店開張 " + "好" * 200) == "新店開張 " + "好" * 155 + "…"
    assert _caption_of("🎉 " + "好" * 200) == "🎉 " + "好" * 158 + "…"
    got = _caption_of("Hi " + FLAG * 100)
    assert got == "Hi " + FLAG * 78 + "…", len(got)

def test_a_hard_cut_never_splits_a_flag_or_a_joined_emoji():
    """At the limit itself, the cut moves back to the start of the emoji it
    would have split: a flag keeps both halves, a family keeps its joiners."""
    for unit, lead in ((FLAG, "Hi "), (FLAG, "Hi! "), (FAMILY, "Hi "), (FAMILY, "Hey there ")):
        caption = lead + unit * 80
        got = _caption_of(caption)
        assert got.endswith("…"), unit
        emoji = got[len(lead):-1]
        assert len(emoji) <= 160 and len(emoji) % len(unit) == 0, (lead, len(emoji))
        assert emoji == unit * (len(emoji) // len(unit))
        assert not got[:-1].endswith(ZWJ)

def test_a_first_sentence_longer_than_the_cap_is_capped_too():
    got = _caption_of("Long " * 60 + "sentence. Second sentence.")
    assert got.endswith("…") and len(got) <= 161
    assert "Second" not in got

def test_the_excerpt_keeps_the_bracket_defang():
    """A stranger's square brackets turn round BEFORE the cut, so the
    excerpt cannot forge a placeholder, and neither can the whole caption a
    share with no link keeps."""
    caption = (
        "x] [image 0a1b2c] [y and then a much longer sentence that goes on past"
        " forty letters. Second sentence here."
    )
    linked = parse_event(_event(text="", shared=_shared(REEL_URL, caption=caption))).body
    assert placeholders_in(linked) == ()
    assert "(image 0a1b2c)" in linked
    assert linked.endswith("forty letters.…]"), linked

    unlinked = parse_event(
        _event(text="", shared=_shared(UNLINKED_STORY_URL, caption=caption)),
    ).body
    assert placeholders_in(unlinked) == ()
    assert unlinked.endswith("Second sentence here.]"), unlinked
    assert "(image 0a1b2c)" in unlinked

def test_an_unlinked_share_keeps_the_whole_caption():
    """Without a link nothing can read the rest of the caption, so the line
    keeps every word; the cover stays trailing."""
    msg = parse_event(_event(
        text="", shared=_shared(UNLINKED_STORY_URL, caption=LONG_CAPTION),
        media={"kind": "image", "url": "https://cdn.example/t.jpg"},
    ))
    assert msg.body == f"[shared story by @some.account — {LONG_CAPTION.strip()}] [cover image]"
    assert "…" not in msg.body

def test_a_reaction_is_a_touch_on_the_message_it_names():
    """The bridge's `reactionEvent`, field for field: recorded beside its
    target by handle, with the reactor as sender and never a body."""
    msg = parse_event({
        "kind": "reaction", "room_id": ROOM, "message_id": "mid.$target",
        "sender_fbid": SENDER_FBID, "emoji": "😂", "removed": False,
        "from_me": False, "timestamp_ms": 1789985625999,
    })
    assert msg is not None and msg.body == "" and msg.edit_of is None
    assert msg.sender_id == SENDER_FBID and msg.timestamp == 1789985625999
    assert msg.touch is not None
    assert (msg.touch.kind, msg.touch.emoji, msg.touch.removed) == ("reaction", "😂", False)
    assert msg.touch.target == EditTarget(message_id="mid.$target")

def test_a_removed_reaction_is_marked_and_nora_s_own_is_dropped():
    removed = parse_event({
        "kind": "reaction", "room_id": ROOM, "message_id": "mid.$target",
        "sender_fbid": SENDER_FBID, "emoji": "😂", "removed": True, "from_me": False,
    })
    assert removed is not None and removed.touch is not None and removed.touch.removed
    assert removed.timestamp == 0          # ingest stamps arrival
    assert parse_event({
        "kind": "reaction", "room_id": ROOM, "message_id": "mid.$target",
        "sender_fbid": NORA_FBID, "emoji": "👀", "removed": False, "from_me": True,
    }) is None

def test_an_unsend_is_a_delete_touch_with_no_sender():
    """`unsendEvent` is a message id and nothing else (`from_me` null by
    contract), so the sender is left empty for ingest to attribute."""
    msg = parse_event({
        "kind": "unsend", "room_id": ROOM, "message_id": "mid.$gone", "from_me": None,
    })
    assert msg is not None and msg.sender_id == "" and msg.body == ""
    assert msg.touch is not None and msg.touch.kind == "delete"
    assert msg.touch.target == EditTarget(message_id="mid.$gone")

def test_a_touch_naming_nothing_is_dropped():
    assert parse_event({"kind": "unsend", "room_id": ROOM, "message_id": ""}) is None
    assert parse_event({"kind": "reaction", "room_id": ROOM,
                        "message_id": "mid.$t", "emoji": ""}) is None

def test_a_reaction_removal_with_no_emoji_is_still_a_removal():
    """The bridge's `DeleteReactionEvent` reuses the reaction struct and may
    carry no emoji; the removal is recorded with `""`, not dropped."""
    msg = parse_event({
        "kind": "reaction", "room_id": ROOM, "message_id": "mid.$target",
        "sender_fbid": SENDER_FBID, "emoji": "", "removed": True, "from_me": False,
    })
    assert msg is not None and msg.touch is not None
    assert (msg.touch.emoji, msg.touch.removed) == ("", True)
