"""Render validated Instagram views through one boundary. Clamp and wrap external and generated
descriptions together because structured references reach the model unwrapped. Exclude private
ids.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...domain.blocks import wrap_outside_text
from .readings import MAX_READ_ITEMS, MAX_READ_VIDEOS
from .results import clamp_chars
from .views import (
    NOT_READ_HERE,
    ItemView,
    PostsView,
    PostView,
    ProfileView,
    Reading,
    Result,
    SearchView,
    StoryView,
)

#: What a story result IS, in a field nothing can mistake for a URL. A model
#: cannot attribute what it was not told, and "there is a `taken_at` in here"
#: is not being told.
SOURCE_KIND = "instagram_story"

#: What a profile result is.
PROFILE_SOURCE_KIND = "instagram_profile"

#: What an account search result IS.
SEARCH_SOURCE_KIND = "instagram_account_search"

#: What a post result is. A reel is a post to the bridge: one route.
POST_SOURCE_KIND = "instagram_post"

#: Frame the source briefly so the model can distinguish a story from prior knowledge.
STORY_FRAMING = (
    "This is their Instagram STORY: it disappears about 24h after it was "
    "posted (`taken_at`, and `expires_at` is when it disappears). If you "
    "mention any of it, say it was their story and when: «his story from "
    "this morning», never «he was at the gym». You saw something "
    "perishable; you don't know where he was."
)

#: Distinguish the author's words from vision notes because they can disagree. A story read by
#: person or handle says nothing about what the asker has seen.
STORY_READ_FRAMING = (
    "Each shows line is a vision model's notes on that frame, so you can see "
    "it too, and a caption is what they wrote; the two can disagree. A frame "
    "with no shows line says why. Each frame's `code` in items opens it with "
    "media_fetch(code=...) for a question the shows line does not answer."
)

#: Added to the story framing when no frame was seen because they were not
#: read HERE (a long video, the video cap, the item cap): each can be read on
#: request, so she is sent to `media_fetch`, never told she could not see it.
STORY_NOT_READ_FRAMING = (
    "Its frames were not read here (each says why): call media_fetch(code=...) "
    "with a frame's code in items to see it, and don't describe a frame from "
    "its caption alone."
)

#: Added to the story framing when every look that ran failed and some
#: frames were not read here: only those can still be opened.
STORY_MIXED_FRAMING = (
    "None of the frames was seen. The ones that were looked at could not be "
    "seen just now; only the ones marked not read here can be opened with "
    "media_fetch(code=...) and their code in items. Don't describe a frame "
    "from its caption alone."
)

#: Added to the story framing when every look at a frame failed.
STORY_UNSEEN_FRAMING = (
    "None of the frames was seen (each says why): say so, and don't describe "
    "them from their captions."
)

#: The post framing when NO media reading was attempted (a caller that
#: passed no `media_fetch`): the result carries the text layer and the
#: links, and seeing an item is `media_fetch` on it.
POST_FRAMING = (
    "One Instagram post: its author, caption and media, in order. This says "
    "nothing about what the media shows: call media_fetch(url=...) on each "
    "item you need to see. The caption is the author's own words."
)

#: Identify who wrote each kind of text because captions and vision notes can disagree. Avoid
#: asking for an itemized report because whoever linked the post has usually seen it.
POST_READ_FRAMING = (
    "One Instagram post, item by item. The caption is what the poster wrote; "
    "each shows line is a vision model's notes on that item, so you can see "
    "it too. The two can disagree, so read them side by side, and take a "
    "shows line as how it looks, not as fact. Whoever shared or linked the "
    "post has usually seen it. An item with no shows line says why, and "
    "where it can be read; every item's link is in items, in the same order, "
    "for media_fetch(url=...), and an item that carries a `code` opens the "
    "same media with media_fetch(code=...) instead."
)

#: Distinguish skipped items from failed inspection because an explicit request can still open
#: them.
POST_NOT_READ_FRAMING = (
    "One Instagram post. Its items were not read here (each says why), so "
    "what they show is not in front of you yet: call media_fetch(url=...) on "
    "an item's link in items to see it. The caption is only what the poster "
    "wrote; don't describe the post from it alone."
)

#: Offer only untried items for follow-up to avoid retrying every failed read.
POST_MIXED_FRAMING = (
    "One Instagram post. None of its items was seen: the ones that were "
    "looked at could not be seen just now, and only the ones marked not read "
    "here can be opened with media_fetch(url=...) on their link in items. "
    "The caption is only what the poster wrote; don't describe the post from "
    "it alone."
)

#: Every look failed. The post WAS read, so the status stays `ok`; what
#: could be wrong is a claim about what it shows, and that is what this
#: withholds.
POST_UNSEEN_FRAMING = (
    "One Instagram post. None of its items was seen (each says why), so the "
    "caption is all there is, and it is only what the poster wrote. Say you "
    "couldn't see the post; don't describe it from the caption."
)

#: Every look failed — but at least one item's media was HELD, so its `code`
#: re-opens it without the expiring url. The note still says nothing was
#: seen, and offers the held handle rather than the link that just failed.
POST_UNSEEN_KEPT_FRAMING = (
    "One Instagram post. None of its items was seen (each says why), so the "
    "caption is all there is, and it is only what the poster wrote. Say you "
    "couldn't see the post; don't describe it from the caption. An item that "
    "carries a `code` in items is held here — media_fetch(code=...) opens it "
    "again without its link."
)

#: `POST_MIXED_FRAMING` with a held item: the looks that ran all failed, but
#: one item's media is held, so its `code` is offered beside the not-read
#: links instead of being lost with the failure.
POST_MIXED_KEPT_FRAMING = (
    "One Instagram post. None of its items was seen: the ones that were "
    "looked at could not be seen just now — an item that carries a `code` in "
    "items is held here, media_fetch(code=...) — and only the ones marked "
    "not read here open with media_fetch(url=...) on their link. The caption "
    "is only what the poster wrote; don't describe the post from it alone."
)

#: Search ranking alone cannot identify the intended person.
SEARCH_FRAMING = (
    "Accounts Instagram's search matched, in its own order. The first is not "
    "always the one they mean: say which looks like a match and why, or list "
    "them. Display names are written by the account owners."
)

#: Cap individual readings to share space. The full cached reading remains available separately.
_READING_MAX_CHARS = 1500

#: The shortest a prose run is ever cut to, so a run the layout squeezes
#: still says something rather than « …». A floored run is this plus the
#: two characters of « …», which is what the layout reserves for it.
_PROSE_FLOOR = 24

#: A story frame's caption's and Instagram's description's own ceiling.
_CAPTION_MAX_CHARS = 800

#: Reserve room for the full Instagram caption because the transcript promises access beyond its
#: first sentence.
_POST_CAPTION_MAX_CHARS = 2200

#: What an item line says when there is no reading to show, by state.
_NOT_SEEN: dict[str, str] = {
    "withheld": "not shown: what it shows has what looks like a phone number or ID in it",
    "failed": "not seen: it could not be looked at just now",
    "timed_out": "not seen: looking at it took too long",
    "not_started": "not seen: there was no time left to look at it",
    "too_long": (
        "not read here: longer than the automatic read limit; "
        "media_fetch(url=...) on its link reads it"
    ),
    "over_video_cap": (
        f"not read here: only {MAX_READ_VIDEOS} videos are read per post or story; "
        "media_fetch(url=...) on its link reads it"
    ),
    "unknown_length": (
        "not read here: a video of unknown length; "
        "media_fetch(url=...) on its link reads it"
    ),
}

#: A story frame's link is never shown, so the lines that offer a re-read name its code.
_STORY_NOT_SEEN: dict[str, str] = {
    **_NOT_SEEN,
    "too_long": (
        "not read here: longer than the automatic read limit; "
        "media_fetch(code=...) with its code reads it"
    ),
    "over_video_cap": (
        f"not read here: only {MAX_READ_VIDEOS} videos are read per post or story; "
        "media_fetch(code=...) with its code reads it"
    ),
    "unknown_length": (
        "not read here: a video of unknown length; "
        "media_fetch(code=...) with its code reads it"
    ),
}

#: The line an item past the item cap says, when the others were read.
_PAST_THE_CAP = f"not read here (past the first {MAX_READ_ITEMS}); media_fetch reads it"


def render(
    result: Result, *, max_chars: int, frame_code: Callable[[str], str] | None = None,
    zone: ZoneInfo, now: int | None = None,
) -> dict[str, Any]:
    """`result` → the model-facing dict. A non-`ok` result is its status and
    Nora's sentence, nothing else; an `ok` one is rendered from its view.
    `frame_code` names each story frame by the turn's code; a frame never carries its link."""
    if result.status != "ok":
        return {"status": result.status, "note": result.note}
    view, now = result.view, int(time.time()) if now is None else now
    if isinstance(view, ProfileView):
        return _profile(view, max_chars)
    if isinstance(view, SearchView):
        return _search(view, max_chars)
    if isinstance(view, PostsView):
        return _posts(view, max_chars, now, zone)
    if isinstance(view, PostView):
        return _post(view, max_chars, now, zone)
    if isinstance(view, StoryView):
        return _story(view, max_chars, frame_code, now)
    raise TypeError(f"no render for {type(view).__name__}")


# ---- profile ------------------------------------------------------------------


def _profile(view: ProfileView, max_chars: int) -> dict[str, Any]:
    text, truncated = clamp_chars(_profile_text(view), max_chars)
    return {
        "status": "ok",
        "source_kind": PROFILE_SOURCE_KIND,
        "text": wrap_outside_text("social_post", "instagram profile", text),
        "truncated": truncated,
    }


def _profile_text(view: ProfileView) -> str:
    """Omit unknown profile fields because an unread value cannot establish a fact."""
    head = f"@{view.username}"
    if view.full_name is not None:
        head += f" ({view.full_name})"
    lines = [head]
    social = view.social

    follows = _yes_no(view.following)
    followed_by = _yes_no(social.followed_by) if social else None
    follow_line = []
    if follows is not None:
        follow_line.append(f"Your account follows them: {follows}")
    if followed_by is not None:
        follow_line.append(f"they follow your account: {followed_by}")
    if follow_line:
        lines.append(" · ".join(follow_line))

    if social:
        if social.is_private is not None:
            lines.append("Private account" if social.is_private else "Public account")
        counts = [
            f"{n} {label}"
            for n, label in (
                (social.follower_count, "followers"),
                (social.following_count, "following"),
                (social.media_count, "posts"),
                (social.clips_count, "reels"),
            )
            if n is not None
        ]
        if counts:
            lines.append(" · ".join(counts))

    has_story = _yes_no(view.has_story)
    if has_story is not None:
        lines.append(f"Story up now: {has_story}")

    if social:
        if social.biography is not None:
            lines.append(f"Bio: {social.biography}")
        else:
            # Read, and empty: a fact about the account, said as one.
            lines.append("Bio: (none)")
    else:
        # The second call failed. Said outright, so an unread bio is never
        # reported as an empty one and «public or private» is never guessed.
        lines.append(
            "Private/public, follower counts, whether they follow your account, and "
            "the bio could not be read just now."
        )
    return "\n".join(lines)


# ---- search -------------------------------------------------------------------


def _search(view: SearchView, max_chars: int) -> dict[str, Any]:
    text, _clamped = clamp_chars(_accounts_text(view), max_chars)
    return {
        "status": "ok",
        "source_kind": SEARCH_SOURCE_KIND,
        "note": SEARCH_FRAMING,
        # References only, shape-checked, no prose: the handle a follow-up
        # names and the badge. Display names are NOT here.
        "accounts": [
            {"username": account.username, "is_verified": account.is_verified}
            for account in view.accounts
        ],
        # Keep display names inside the bounded untrusted block.
        "text": wrap_outside_text("social_post", "instagram account search", text),
        "truncated": view.truncated,
    }


def _accounts_text(view: SearchView) -> str:
    """State each badge before the display name because a name can imitate a badge."""
    lines = []
    for number, account in enumerate(view.accounts, start=1):
        badge = "verified" if account.is_verified else "not verified"
        line = f"{number}. @{account.username}, {badge}"
        if account.full_name is not None:
            line += f", name: {account.full_name}"
        lines.append(line)
    return "\n".join(lines)


# ---- post ---------------------------------------------------------------------


def _posts(view: PostsView, max_chars: int, now: int, zone: ZoneInfo) -> dict[str, Any]:
    """Summaries only: opening a listed link uses the existing post read."""
    entries = []
    budget = max_chars // max(1, len(view.posts))
    for post in view.posts:
        head = post.kind + _post_age(post.taken_at, now, zone)
        if post.collab:
            head += " (co-authored)"
        blocks: list[_Block] = [[head]]
        if post.caption:
            blocks.append([_Prose("caption: ", post.caption, _CAPTION_MAX_CHARS)])
        text, shortened = _lay_out(blocks, budget)
        entries.append({
            "link": post.link, "kind": post.kind, "taken_at": post.taken_at,
            "text": wrap_outside_text("social_post", "instagram post", text),
            "truncated": shortened,
        })
    return {
        "status": "ok", "posts": entries,
        "note": "Recent posts and reels, newest first except pinned posts. "
                "These are captions, not a reading of the media. Open a post's link "
                "with social_fetch to see it. Use next_cursor with the same subject "
                "to continue; null means the list ended.",
    }


def _post(view: PostView, max_chars: int, now: int, zone: ZoneInfo) -> dict[str, Any]:
    text, shortened = _lay_out(_post_blocks(view, now, zone), max_chars)
    out: dict[str, Any] = {
        "status": "ok",
        "source_kind": POST_SOURCE_KIND,
        "note": _post_note(view),
        # References only: the machine-usable handoff to `media_fetch`, in
        # the same order as the numbers in `text`.
        "items": [_item_ref(item) for item in view.items],
        "text": wrap_outside_text("social_post", "instagram post", text),
        "truncated": shortened or view.more,
    }
    if view.author is not None:
        # Shape-checked as a handle, so it cannot carry prose.
        out["author"] = view.author
    if view.taken_at is not None:
        out["taken_at"] = view.taken_at
    return out


def _post_blocks(view: PostView, now: int, zone: ZoneInfo) -> list[_Block]:
    """Put the labeled caption last so no trusted statement follows outside prose."""
    head = f"Post by @{view.author}" if view.author is not None else "Post"
    if view.taken_at is not None:
        head += _post_age(view.taken_at, now, zone)
    count = len(view.items)
    head += f" · {count} item" + ("" if count == 1 else "s")
    blocks: list[_Block] = [[head]]
    looked = _looked(view.items)
    blocks += [
        _item_block(number, item, now=None, looked=looked)
        for number, item in enumerate(view.items, 1)
    ]
    if view.caption is not None:
        blocks.append([_Prose("caption: ", view.caption, _POST_CAPTION_MAX_CHARS, first=True)])
    return blocks


def _post_note(view: PostView) -> str:
    # Failed-look framing can offer a verified custody code instead of the failed link.
    # Seen and never-looked framing remain unchanged.
    kept = any(
        item.reading is not None and item.reading.code for item in view.items
    )
    key = _outcome(view.items)
    if kept and key in ("mixed", "unseen"):
        key = f"{key}_kept"
    return {
        "none": POST_FRAMING, "read": POST_READ_FRAMING,
        "not_read": POST_NOT_READ_FRAMING, "mixed": POST_MIXED_FRAMING,
        "unseen": POST_UNSEEN_FRAMING,
        "mixed_kept": POST_MIXED_KEPT_FRAMING,
        "unseen_kept": POST_UNSEEN_KEPT_FRAMING,
    }[key]


def _looked(items: tuple[ItemView, ...]) -> bool:
    return any(item.reading is not None for item in items)


def _outcome(items: tuple[ItemView, ...]) -> str:
    """Separate unattempted items from failures so follow-up advice matches actual coverage."""
    if not _looked(items):
        return "none"
    readings = [item.reading for item in items]
    if any(r is not None and r.state in ("seen", "withheld") for r in readings):
        return "read"
    not_read = any(r is None or r.state in NOT_READ_HERE for r in readings)
    failed = any(r is not None and r.state not in NOT_READ_HERE for r in readings)
    if not_read and failed:
        return "mixed"
    if not_read:
        return "not_read"
    return "unseen"


# ---- story --------------------------------------------------------------------


def _story(
    view: StoryView, max_chars: int, frame_code: Callable[[str], str] | None, now: int,
) -> dict[str, Any]:
    text, truncated = _lay_out(_story_blocks(view, now), max_chars)
    out: dict[str, Any] = {
        "status": "ok",
        # WHAT this is, explicitly. A story result that says only «here are
        # some URLs» is a result the model can only describe as a fact about
        # the world, and a fact about the world does not expire.
        "source_kind": SOURCE_KIND,
        "note": _story_note(view),
        # References only; the captions and readings are NOT here, because
        # this dict reaches the model whole and prose in `items` would sit
        # outside the wrap and the clamp.
        "items": [_frame_ref(item, frame_code) for item in view.items],
        "text": wrap_outside_text("social_post", "instagram story", text),
        "truncated": truncated,
    }
    if view.author is not None:
        out["author"] = view.author
    if view.expires_at is not None:
        # The reel's `expiring_at` bounds the whole set, beside the note
        # that refers to it.
        out["expires_at"] = view.expires_at
    return out


def _story_blocks(view: StoryView, now: int) -> list[_Block]:
    """Keep newest-first frame order and show age alongside each reading."""
    blocks: list[_Block] = [[f"Story by @{view.author}"]] if view.author is not None else []
    looked = _looked(view.items)
    blocks += [
        _item_block(number, item, now=now, looked=looked, story=True)
        for number, item in enumerate(view.items, 1)
    ]
    return blocks


def _story_note(view: StoryView) -> str:
    added = {
        "none": "", "read": STORY_READ_FRAMING,
        "not_read": STORY_NOT_READ_FRAMING, "mixed": STORY_MIXED_FRAMING,
        "unseen": STORY_UNSEEN_FRAMING,
    }[_outcome(view.items)]
    return f"{STORY_FRAMING} {added}" if added else STORY_FRAMING


# ---- items --------------------------------------------------------------------


def _item_ref(item: ItemView) -> dict[str, Any]:
    """Restrict reusable references to structured media data because prose requires wrapping."""
    ref: dict[str, Any] = {"kind": item.kind, "url": item.url}
    if item.reading is not None and item.reading.code:
        ref["code"] = item.reading.code
    if item.duration_seconds is not None:
        ref["duration_seconds"] = item.duration_seconds
    if item.taken_at is not None:
        ref["taken_at"] = item.taken_at
    return ref


def _frame_ref(item: ItemView, frame_code: Callable[[str], str] | None) -> dict[str, Any]:
    """A story frame's reference: its turn code in place of the CDN link, which stays here."""
    ref = {key: value for key, value in _item_ref(item).items() if key not in ("url", "code")}
    if frame_code is not None:
        ref["code"] = frame_code(item.url)
    return ref


def _item_block(
    number: int, item: ItemView, *, now: int | None, looked: bool, story: bool = False,
) -> _Block:
    """Mark skipped items with a follow-up path and put outside captions last."""
    line = f"{number}. {item.kind}"
    if item.duration_seconds is not None:
        line += f", {round(item.duration_seconds)}s"
    if now is not None:
        line += _age(item.taken_at, now)
    block: _Block = [line]
    if item.reading is not None:
        block.append(_reading_line(item.reading, story=story))
    elif looked:
        block.append(_PAST_THE_CAP)
    if item.caption is not None:
        block.append(_Prose("caption: ", item.caption, _CAPTION_MAX_CHARS))
    if item.alt_text is not None:
        block.append(_Prose("Instagram's description: ", item.alt_text, _CAPTION_MAX_CHARS))
    return block


def _reading_line(reading: Reading, *, story: bool = False) -> _Line:
    """Keep coverage outside clipping because losing the caveat implies a complete read."""
    if reading.state == "seen" and reading.text:
        suffix = f" {_clean(reading.coverage)}" if reading.coverage else ""
        return _Prose("shows: ", reading.text, _READING_MAX_CHARS, suffix)
    lines = _STORY_NOT_SEEN if story else _NOT_SEEN
    return lines.get(reading.state, lines["failed"])


# ---- the layout: everything fits, and nothing is dropped ----------------------


@dataclass(frozen=True)
class _Prose:
    """A run of stranger or model prose on one line. `prefix` and `suffix`
    are Nora's (a label, a coverage sentence) and are always kept whole;
    `text` is what the layout shortens, never past `cap`."""

    prefix: str
    text: str
    cap: int
    suffix: str = ""
    #: Served before the others share the rest (a post's caption), leaving
    #: every other run at least `_PROSE_FLOOR`.
    first: bool = False


_Line = str | _Prose
_Block = list[_Line]


def _lay_out(blocks: list[_Block], max_chars: int) -> tuple[str, bool]:
    """Share space across items because clipping the tail loses captions and later frames."""
    runs = [line for block in blocks for line in block if isinstance(line, _Prose)]
    wants = [len(_cut(_clean(run.text), run.cap)) for run in runs]
    fixed = sum(
        len(line) if isinstance(line, str) else len(line.prefix) + len(line.suffix)
        for block in blocks for line in block
    ) + sum(len(block) - 1 for block in blocks) + 2 * max(0, len(blocks) - 1)
    shares = _allot(runs, wants, max_chars - fixed)
    rendered, shortened = _render_runs(blocks, shares, wants)
    overflow = len("\n\n".join(rendered)) - max_chars
    if overflow > 0:
        # The backstop: take the overflow out of the caption, down to one
        # character and « …», before anything is cut whole.
        for i, run in enumerate(runs):
            if run.first and overflow > 0:
                cut = min(overflow, shares[i] - 3)
                if cut > 0:
                    shares[i] -= cut
                    overflow -= cut
        rendered, shortened = _render_runs(blocks, shares, wants)
    text = "\n\n".join(rendered)
    if len(text) > max_chars:
        shortened = True
        keep_last = any(isinstance(line, _Prose) and line.first for line in blocks[-1])
        if keep_last and len(blocks) > 1:
            room = max(0, max_chars - len(rendered[-1]) - 4)
            head, _ = clamp_chars("\n\n".join(rendered[:-1]), room)
            text = f"{head}\n\n{rendered[-1]}"
        else:
            text, _ = clamp_chars(text, max_chars)
    return text, shortened


def _render_runs(
    blocks: list[_Block], shares: list[int], wants: list[int],
) -> tuple[list[str], bool]:
    """Each block, rendered, with each prose run in exactly its share."""
    shortened = False
    rendered: list[str] = []
    k = 0
    for block in blocks:
        lines = []
        for line in block:
            if isinstance(line, str):
                lines.append(line)
                continue
            share, want = shares[k], wants[k]
            k += 1
            body = _clean(line.text)
            if share >= want:
                piece = _cut(body, line.cap)
                shortened |= len(body) > line.cap
            else:
                piece = _cut(body, max(1, share - 2))
                shortened = True
            lines.append(f"{line.prefix}{piece}{line.suffix}")
        rendered.append("\n".join(lines))
    return rendered, shortened


def _allot(runs: list[_Prose], wants: list[int], room: int) -> list[int]:
    """Reserve each run's minimum before allocating priority and shared space."""
    shares = [min(want, _PROSE_FLOOR + 2) for want in wants]
    left = room - sum(shares)
    if left <= 0:
        return shares
    for i, run in enumerate(runs):
        if run.first:
            extra = min(wants[i] - shares[i], left)
            shares[i] += extra
            left -= extra
    rest = [i for i, run in enumerate(runs) if not run.first]
    extras = _water_fill([wants[i] - shares[i] for i in rest], left)
    for i, extra in zip(rest, extras, strict=True):
        shares[i] += extra
    return shares


def _water_fill(wants: list[int], room: int) -> list[int]:
    """Satisfy short runs first so longer ones can share unused space fairly."""
    shares = [0] * len(wants)
    left = max(0, room)
    order = sorted(range(len(wants)), key=wants.__getitem__)
    for done, i in enumerate(order):
        shares[i] = min(wants[i], left // (len(wants) - done))
        left -= shares[i]
    return shares


def _clean(text: str) -> str:
    """Collapse lines and replace brackets so prose cannot forge media markers."""
    return " ".join(text.split()).replace("[", "(").replace("]", ")")


def _cut(text: str, limit: int) -> str:
    """`text` clamped to `limit`, marked with « …» when cut."""
    clamped, _ = clamp_chars(text, limit)
    return clamped


def _yes_no(value: bool | None) -> str | None:
    if value is None:
        return None
    return "yes" if value else "no"


def _post_age(taken_at: int, now: int, zone: ZoneInfo) -> str:
    """Show relative age for recent posts and dates beyond two months."""
    delta = now - taken_at
    if delta < 0:
        return ""
    if delta < 3600:
        return f" · {max(1, delta // 60)}m ago"
    if delta < 86400:
        return f" · {delta // 3600}h ago"
    if delta < 60 * 86400:
        return f" · {delta // 86400}d ago"
    return f" · posted {datetime.fromtimestamp(taken_at, tz=zone).date()}"


def _age(taken_at: int | None, now: int) -> str:
    """Express story age because raw epoch values lack a model-visible reference instant."""
    if taken_at is None:
        return ""
    delta = now - taken_at
    if delta < 0:  # clock skew between us and Instagram: say nothing rather than "in 3h"
        return ""
    if delta < 3600:
        return f" · {max(1, delta // 60)}m ago"
    if delta < 86400:
        return f" · {delta // 3600}h ago"
    # A story older than 24h should not exist; if one arrives, say so plainly
    # rather than rendering a day count that implies it is still live.
    return f" · {delta // 86400}d ago (past its 24h expiry)"
