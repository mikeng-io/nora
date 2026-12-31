"""Reads admitted site by site: backfill and wake bookkeeping, replay as-of, series completion,
drafts, offers.

Each admitted site names its statement and the fingerprint of the function that owns it, so
any edit to that function fails the gate until the site is reviewed and pinned again.
"""

from collections import Counter
from collections.abc import Callable

from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site

#: The excuse a backfill bookkeeping read carries when the scanner sees no guard.
BACKFILL_EXCUSE = "backfill-bookkeeping"
#: The excuse of a wake claim read that returns lifecycle keys and times only.
WAKE_EXCUSE = "wake-bookkeeping"
BACKFILL_MODULES = frozenset({
    "nora.subject.backfill",
    "nora.subject.backfill_state",
})
_DRIVER, _STATE = sorted(BACKFILL_MODULES)

# The driver runs only on a nora_backfill_* clone (`_require_clone` refuses any other name).
# These reads are its own cursor, claim, partial and sizing bookkeeping: they return ids,
# counts, times or a yes/no, never graph content, and nothing from them reaches a model.
BACKFILL_SITES: dict[Site, tuple[str, str]] = {
    Site(_DRIVER, "_window_passes", "6483a2787a0a110173d0"): (
        "a6406049bf41c637cffd",
        "Lists the pass ids of the unit's wake claims first claimed in one window, for the "
        "window's checkpoint line; returns ids only.",
    ),
    Site(_DRIVER, "census", "d5299fa71fd47dd944aa"): (
        "4e8a5371ef35beb81663",
        "Counts the unit's stored input rows per UTC day and source to size a run; returns "
        "counts only, without a model.",
    ),
    Site(_DRIVER, "first_message", "32e7a6f30137f57bd928"): (
        "11cde49e0b963ed32376",
        "Reads the unit's earliest message time, the run's default start; returns one time.",
    ),
    Site(_STATE, "_claimable_past", "5309a3f12defa035cc9e"): (
        "99ba56ca2488a062f7b8",
        "Selects the keys of the unit's open reminder occurrences due before the cutover that "
        "no proactive claim has closed, under the intention read guard.",
    ),
    Site(_STATE, "finalize", "5149f0d039a8ed1577c0"): (
        "07c02f722d92c709762c",
        "Runs the past-reminder key selection before and after closing those reminders as "
        "history at the cutover; keys only.",
    ),
    Site(_STATE, "finalize", "5e4327920d29b13ee2fd"): (
        "07c02f722d92c709762c",
        "Counts the unit's reminder occurrences due at or after the cutover, left for the "
        "live app; returns one count.",
    ),
    Site(_STATE, "recover", "2fd2e73d10560316c88f"): (
        "1f809a427fb07920e811",
        "Lists the pass ids of the unit's wake claims a dead process left claimed, to park "
        "or release them; returns ids only.",
    ),
    Site(_STATE, "resume_at", "6791286f729ca52fec94"): (
        "c5f2e893cc26c97c48ca",
        "Reads the unit's cursor and its latest wake claim time to resume; returns two times.",
    ),
    Site(_STATE, "unsettled_units", "92aee758f7b45c29f2c2"): (
        "0eea9db4761ae375a5f4",
        "Lists other units with a wake claim in flight or an unruled partial, so a unit "
        "switch waits for settled state; returns unit names only.",
    ),
}
_OBSERVATIONS = "nora.infra.sql.observations"
#: A replayed pass's room-object reads: the store applies the occurrence and receipt ceilings
#: in SQL, under the same scope guard as the live reads.
AS_OF_SITES: dict[Site, tuple[str, str]] = {
    Site(_OBSERVATIONS, "SqlObservationStore._heads_as_of", "ca042e2abba0eb90736e"): (
        "89a07a482499b95ebc13",
        "Lists objects with observations occurred and received by the replay instant, under "
        "the observation scope guard; each is then folded from those rows alone.",
    ),
    Site(_OBSERVATIONS, "SqlObservationStore.head_for_handle", "e3bf6b1e2b9cb6b04451"): (
        "6b3d039daba96589bdc9",
        "Resolves an exact handle among observations occurred and received by the replay "
        "instant, under the same scope guard, then folds it as of that instant.",
    ),
}
_MATCHER = ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch._series_pending")
_SERIES_OWNER = "5e45c07dabfb6b2d5a36"
#: A recurring series' completion: one count of closed occurrences whose own pass delivered,
#: under the act read's visibility guards; counts and a verdict only, nothing reaches a model.
SERIES_SITES: dict[Site, tuple[str, str]] = {
    Site(*_MATCHER, fingerprint): (_SERIES_OWNER, proof) for fingerprint, proof in (
        ("6a97c1532fd88fbcc1db",
         "Counts a series' published occurrences and those whose closed proactive claim's pass "
         "holds a matching delivery with a done latest outcome, keyed by the exact series; "
         "returns two counts."),
        ("bc88a09b6c82f18b4e2e",
         "Tests whether the claiming pass holds a live, visible act matching the intention's own "
         "delivery, found by unit and pass; returns one yes or no inside the series count."),
        ("b11ab0ecf5fafc48c89a",
         "Reads that act's latest registered, visible outcome verdict; returns one verdict inside "
         "the series count."),
    )
}
_PICKS = "nora.conversation.adapters.picks_store"
_HOLDER = "nora.memory.adapters.offer_holder"
#: An offer's reads beside the member read: ids and one yes or no for it to admit, and what a
#: pick's own transaction checks.
OFFER_SITES: dict[Site, tuple[str, str]] = {
    Site(_PICKS, "_find", "626d8699605d7c79a57c"): (
        "573a202ffd18083d7e4c",
        "Reads one person's own visible pick by its operation id, with the offer it was made "
        "on; returns their own option and its time.",
    ),
    Site(_PICKS, "_head", "f4afb83926bf265b7e12"): (
        "7af585e49cedaff2f3cf",
        "Reads one live, visible offer head by exact unit and id inside the pick's "
        "transaction; its options and the people asked decide the pick and are never "
        "returned.",
    ),
    Site(_HOLDER, "SqlOfferHolders.holder", "44b2d90bed4ac47115c3"): (
        "c796e9cea332bb1e3456",
        "Runs the holder selection for one offer; returns its unit and one intention id, "
        "which the member read then admits or not.",
    ),
    Site(_HOLDER, "SqlOfferHolders.waiting", "ac380cb424db52bd9992"): (
        "4fe79ec582bf72bbaee9",
        "Lists the visible open intentions of one unit that wait on an offer; returns pairs "
        "of ids with the offer's closing time, which the member read then admits or not.",
    ),
    Site(_HOLDER, "_holder", "0c8885a29e83523a3857"): (
        "4c9acd170bda0456b1fe",
        "Selects the unit, id and state of the visible intention that waits for one offer.",
    ),
    Site(_HOLDER, "hold_open", "1162fc4162580a5405e8"): (
        "b903766786c03fc0fed8",
        "Share-locks that row inside a pick's transaction; returns whether it is open.",
    ),
    Site(_HOLDER, "waits_on_offer", "b5347e19cc093d740ede"): (
        "69b0f98c2a4afa0534f5",
        "Tests one visible open intention by exact unit and id; returns whether it waits on "
        "an offer.",
    ),
}
_DRAFTS = "nora.conversation.adapters.drafts_store"
#: A draft's only graph read: whether the message that asked for it may still be read.
DRAFT_SITES: dict[Site, tuple[str, str]] = {
    Site(_DRAFTS, "SqlDrafts._one", "30765582909b37f4fe85"): (
        "9fb15d807d16e52b82b2",
        "Reads one of a person's own drafts; a waiting one only while the message that asked "
        "for it may be read. Returns the draft, never the message.",
    ),
    Site(_DRAFTS, "SqlDrafts.page", "b094bc7126e2fc1a55c9"): (
        "ec3c7678e9edee990336",
        "Pages a person's own drafts under the same test of each asking message; returns "
        "drafts, never a message.",
    ),
    Site(_DRAFTS, "_stands", "4a07b6ad930da2c683ed"): (
        "bf5f03ca9943e0a3a0af",
        "Tests that the asking message, found by its id, is live, visible and not forgotten; "
        "one yes or no inside a draft's own statement.",
    ),
}
_WAKE = "nora.memory.adapters.wake_claims"
WAKE_SITES: dict[Site, tuple[str, str]] = {
    Site(_WAKE, "spent_triggers", "4ca434d4783648219b42"): (
        "df087d74d7b00c058e0f",
        "Reads pass, rule, room and settlement time of the named unit's closed wake claims, "
        "only under the braked rules with a waiting stimulus and each back to the local midnight "
        "and cooldown before its oldest one; keys and times only.",
    ),
    # What `nora work-door` answers with: when the unit is next owed a look.
    Site(_WAKE, "SqlWakeClaims.next_look", "d1c878d9d0ff4538a8d2"): (
        "419c025d9b25fbe58dd0",
        "Reads when the named unit's oldest unsettled wake claim was made; returns one time.",
    ),
    Site(_WAKE, "SqlWakeClaims.next_look", "812d64b77f5241a5dd62"): (
        "419c025d9b25fbe58dd0",
        "Decides when the named unit is next owed a wake from the pending read the claim itself "
        "makes, under the same visibility guard; returns one time.",
    ),
    Site("nora.memory.adapters.proactive_claims", "SqlProactiveClaims.next_free",
         "14678823ed7a724f5072"): (
        "3533511763493c02e345",
        "Reads when the named unit's resting occurrences may be tried again, from the due "
        "list's own read under the same visibility guard; one time leaves the store.",
    ),
    Site("nora.memory.adapters.proactive_claims", "SqlProactiveClaims.next_free",
         "e75915ea26941453f050"): (
        "3533511763493c02e345",
        "Reads when the named unit's oldest held proactive claim was made; returns one time.",
    ),
    # What tells that a pass was cut off, and which later one took up what it left.
    Site("nora.memory.adapters.proactive_claims", "_its_room_held",
         "62437cd3c9476ae95c12"): (
        "6a2fd96e8ea58ba40b45",
        "Reads the room one exact intention of a unit came from, "
        "to ask whether a process still holds it; returns one yes or no.",
    ),
    Site("nora.memory.adapters.proactive_claims", "pass_before",
         "fc795ab870e6b5e2c914"): (
        "020a71885f512a55c567",
        "Reads which pass held the exact claim that is taken again; "
        "only pass names are returned.",
    ),
    # Which reflections there were, for an evaluation that plays one of them again.
    Site("nora.subject.past_reflections", "closed_reflections", "77e56f5b7648f03932bd"): (
        "3d60b02d7ecdfdbafb84",
        "Lists the named unit's closed wake claims of a time span, by pass: pass name, claim "
        "time, state and trigger keys, to find the real reflections an evaluation replays; no "
        "row's words are read.",
    ),
    Site("nora.subject.past_reflections", "recorded_reflection", "aa81757d8523b59da6ab"): (
        "6706ceb85e26db37511e",
        "Reads the claims and the recording times of one named past pass, to run it again on a "
        "copy; trigger keys, times and states only, no row's words.",
    ),
    Site("nora.subject.past_reflections", "recorded_reflection", "d3a38dd0ab511a212832"): (
        "6706ceb85e26db37511e",
        "Reads when the one named past pass was first recorded as taken up; a time only.",
    ),
    Site("nora.subject.past_reflections", "play_reflection", "a89ea014e34419393191"): (
        "4211a27072cfcf8823ef",
        "Reads the kind and state of the claims that the replayed pass left open, on the "
        "disposable copy; no row's words.",
    ),
} | {
    # A told look starts no later pass, so the due list also reads its own delivery's verdict.
    Site("nora.memory.adapters.proactive_claims", symbol, fingerprint): (owner, proof)
    for symbol, fingerprint, owner, proof in (
        ("_waiting", "5742ea5a7d8bdf0d5202", "6ecdffb63df166a4e61c",
         "Lists occurrences of open, visible intentions without a proactive claim or "
         "with a released one, less a repeating look that has told its person; returns "
         "scheduling keys, the delivery room and who is owed."),
        ("_look_told", "3cd93622edb77cb29cd9", "cd5ed95e679b26da2994",
         "Tests whether a repeating look has a fulfilling delivery of its own whose latest "
         "outcome is done, by exact unit and intention; returns one yes or no to the due "
         "list."),
        ("_look_told", "d86d75d6ba83a8c7fffa", "cd5ed95e679b26da2994",
         "Projects a constant for a fulfilling delivery of the exact unit and intention "
         "whose latest outcome is done."),
        ("_look_told", "02d6b6cc562fb64892f3", "cd5ed95e679b26da2994",
         "Reads the latest outcome verdict of that exact delivery; compared inside the test "
         "and never returned."),
    )
} | {
    # A changed series goes on from its next day, so its revision reads what the last one had.
    Site(f"nora.memory.adapters.{module}", symbol, fingerprint): (owner, proof)
    for module, symbol, fingerprint, owner, proof in (
        ("delivery_arbitration", "_other_occurrence", "c50efb2460efe522e454",
         "c6f4f570d6408cf2090d",
         "Compares the exact claim of each prior send with one occurrence, for the revisions "
         "of one series in one unit; the SQL result is a bit."),
        ("delivery_arbitration", "series_replaced", "4b9cbd3d3c9d2d277a99",
         "d6cdd041673754ec10cc",
         "Tests whether the exact repeating intention has a newer revision in its unit; "
         "returns one yes or no."),
        ("delivery_arbitration", "series_replaced", "d09b228fd6f7051743db",
         "d6cdd041673754ec10cc",
         "Tests whether the exact repeating intention has a newer revision in its unit; "
         "returns one yes or no."),
        ("proactive_claims", "published_occurrences", "73524a375e95c1664ab1",
         "e3a29af25a147d4741ac",
         "Lists when any version of one series came due, with its trigger and whether each time "
         "is settled and was said, for the revision that replaces the last one; times, triggers "
         "and bits only."),
    )
} | {
    # What a voice asked for is kept with less, so a due promise reads how it was asked for.
    Site("nora.memory.adapters.intention_lineage", "asked_aloud", fingerprint): (
        "ff4b23f3a88b50c8ca35",
        "Tests whether the turn that opened one exact intention of a unit, or one it replaces, "
        "answered a live call; only pass names are compared and one yes or no is returned.",
    )
    for fingerprint in (
        "2cc7ce07f8f65d5876ed",
        "5eec4740e1d6836f035c",
        "ad208fe4a00111a39273",
        "b03ba29835b1679d0e62",
        "bd9940127f6cd7e2a642",
        "e1276ba629401c1e89dc",
    )
}
#: The lines of a live call: each read names one exact call or line and hides what was withdrawn.
CALL_SITES: dict[Site, tuple[str, str]] = {
    Site("nora.infra.sql.spoken_lines", symbol, fingerprint): (owner, proof)
    for symbol, fingerprint, owner, proof in (
        ("call_lines", "46f82ce5fe363b98632d",
         "e59b438a09f15ce48f59",
         "Lists the visible said lines of one exact call in its unit, for that call's "
         "deed."),
        ("close_open_lines", "a84760b16020881e826a",
         "cff0abce61a454df192b",
         "Lists the visible lines of one exact call by its handle, to end those still "
         "open."),
        ("heard_line_in", "8dcc3d675ab82842631b",
         "85d55ae84b139557a337",
         "Locks the exact open line of hers that is being heard; a withdrawn line is not "
         "read."),
        ("settle_line_in", "3ecf1bfc770acb4e68d2",
         "7ceb9089405e0286300c",
         "Locks the exact line of a live call that the same transaction ends; a withdrawn "
         "line is not read."),
    )
}
#: The act check records the verdict
#: and authority state already used by the act check. The wake and edit owners changed around
#: their pinned reads, which keep their statements.
REVIEWED_OWNER_CHANGES: dict[Site, str] = {
    Site("evals.journey_graph", "JourneyGraph._act",
         "c88d066ee3f1f6cb7ef1"): "cf98ccd6b18467a2d719",
    # The prior-send reads are the same; one filter keeps a told look's earlier delivery.
    Site("nora.memory.adapters.delivery_arbitration", "_acts",
         "23159095f83348cba73d"): "c378ac8285c2d56497dd",
    Site("nora.memory.adapters.delivery_arbitration", "_acts",
         "838be6889e5463cde735"): "c378ac8285c2d56497dd",
    # The prior claim is read the same, once the unit is on; what it returns also names its pass.
    Site("nora.memory.adapters.proactive_claims", "SqlProactiveClaims.claim",
         "89816c834109ade9cc33"): "bcf5f21ee5e77efe6473",
    # Whether a post is gone is asked the same; the copy that stands for it is of a unit that is on.
    Site("nora.infra.sql.social_stream", "SqlSocialStreamStore._readable",
         "98382060a619131b8768"): "f49c11ae0e2384636782",
    Site(_WAKE, "wake_history", "08be5c9fd2cb6563929c"): "b5429b3dd7486b61a118",
    Site(_WAKE, "wake_history", "65a87d5bb5dfb3c0713d"): "b5429b3dd7486b61a118",
    # The parent read is the same, after the lock of its room; word of a file the edit took off
    # follows the insert, and a bot's edit wakes nobody.
    Site("nora.infra.sql.record_store", "SqlRecordStore.append_edit",
         "5dfd277b4e165e297d59"): "f5401789f8607ed8f709",
    # The expiry read is the same; the absence written after it also stores its coverage.
    Site("nora.infra.sql.rollups", "SqlRollupStore.append_absence",
         "16ca47c22fabf9080526"): "727127a14e7f142e7a05",
    # A learned skill is graded like a lesson; the existence bit after the target read is the same.
    Site("nora.memory.adapters.review_grades", "check_grade",
         "9d829b6a1a03017a859f"): "d79cad7000ab44264bbe",
}
REVIEWED_SITES = (
    BACKFILL_SITES | AS_OF_SITES | SERIES_SITES | DRAFT_SITES | OFFER_SITES | WAKE_SITES
    | CALL_SITES)


def require_reviewed_read(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    """The site is listed, its function is unchanged since review and its pin says so."""
    owner, proof = REVIEWED_SITES[site]
    assert node_fingerprint(site.module, site.symbol, load) == owner == entry["owner"], site
    assert entry["proof"] == proof, site
    if site in AS_OF_SITES | SERIES_SITES | DRAFT_SITES | OFFER_SITES | CALL_SITES:
        assert entry["guard"] == "guarded", site
    elif entry["guard"] != "guarded":
        excuse = WAKE_EXCUSE if site in WAKE_SITES else BACKFILL_EXCUSE
        assert entry["guard"] == "excused" and entry["excuse"] == excuse, site


def require_reviewed_owner(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    owner = REVIEWED_OWNER_CHANGES[site]
    assert node_fingerprint(site.module, site.symbol, load) == owner, site
    assert entry["reclassification"]["owner"] == owner, site


def require_entry(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    """A backfill read enters only site by site, as reviewed; no other class admits one."""
    assert site.module not in BACKFILL_MODULES or site in BACKFILL_SITES, site
    if site in REVIEWED_SITES:
        require_reviewed_read(site, entry, load)
    else:
        assert entry.get("excuse") not in (BACKFILL_EXCUSE, WAKE_EXCUSE), site
    if site in REVIEWED_OWNER_CHANGES:
        require_reviewed_owner(site, entry, load)


def reviewed_discoveries(
    rows: dict[Site, dict], old: dict[Site, dict], load: Callable[[str], str | None],
) -> Counter[Site]:
    """New sites this review admits; any other new site still has to shrink the pins."""
    found: Counter[Site] = Counter()
    for site in rows.keys() - old.keys():
        if site in REVIEWED_SITES:
            require_reviewed_read(site, rows[site], load)
            found[site] = rows[site]["count"]
    return found
