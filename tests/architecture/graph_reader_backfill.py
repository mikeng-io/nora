"""Reads admitted site by site: backfill and wake bookkeeping, replay as-of, series completion.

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
    "nora.memory.adapters.cutover_import",
    "nora.subject.backfill",
    "nora.subject.backfill_state",
})
_IMPORT, _DRIVER, _STATE = sorted(BACKFILL_MODULES)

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
    Site(_IMPORT, "_advance_sequences", "a6375437db434308b45b"): (
        "fb019ed4256d63cc08ef",
        "Reads the maximum integer id of each imported sequence table inside the cutover "
        "import transaction to advance its Postgres sequence; returns one integer per table.",
    ),
    Site(_IMPORT, "_check_source_wakes", "7777dec7cbc54ac484bd"): (
        "6ddbf79a18e54a6059b0",
        "Lists unit, pass_id and claimant of in-flight wake claims in the finished copy to "
        "refuse an unsettled cutover import; returns claim keys only.",
    ),
    Site(_IMPORT, "_check_source_wakes", "f6e093f1732e0643f8ca"): (
        "6ddbf79a18e54a6059b0",
        "Lists distinct unit and pass_id of parked wake claims in the finished copy to detect "
        "unruled partial wakes before cutover import; returns pass keys only.",
    ),
    Site(_IMPORT, "_load_snapshots", "219705c3530aa930afcb"): (
        "755de3880ecdb9ddcb98",
        "Reads ordered row_history rows for cutover-managed tables from the read-only finished "
        "copy to renumber and copy graph history into the target; offline cutover only.",
    ),
    Site(_IMPORT, "_pass_wrote", "1bc97ae2ad28f138eefd"): (
        "d05d9c0068dbf5e8251b",
        "Builds per-table EXISTS predicates by unit and pass id to test whether a parked pass "
        "left graph rows; returns no row data.",
    ),
    Site(_IMPORT, "_pass_wrote", "c84195917821b7c80db4"): (
        "d05d9c0068dbf5e8251b",
        "Evaluates whether a parked pass left any graph row in the finished copy to refuse "
        "unruled partial wakes before cutover import; returns one boolean.",
    ),
    Site(_IMPORT, "_read_all_rows", "9e84894470589fbf1e60"): (
        "4d24af45fdaaa59e4f7b",
        "Reads complete table snapshots inside the offline cutover import transaction to pair "
        "social copies, merge derived rows and copy graph rows; never reaches a model.",
    ),
    Site(_IMPORT, "_read_missing_evidence", "9aa318363edb3bb7c089"): (
        "04089b1a302938767dff",
        "Reads source evidence rows absent from the target to compute content digests and "
        "occurred_at for cutover tombstones; offline cutover only.",
    ),
    Site(_IMPORT, "_read_pk_set", "51f3593c1f5b9f556517"): (
        "a067f1f4e2c06c602ba2",
        "Reads primary-key tuples of production and copy tables during offline cutover import "
        "to detect conflicts and count source-only rows; returns keys only.",
    ),
    Site(_IMPORT, "_read_row_count", "ccb11d2f83b3fb1ad9ac"): (
        "928f80a45862063ccfa6",
        "Counts rows per table during offline cutover import to populate the per-rule import "
        "report; returns one count per table.",
    ),
    Site(_IMPORT, "_read_unworked_stimuli", "35e8fc2550a2e5f2c6b4"): (
        "5d8cb4081fdeaf6b8771",
        "Counts wake-eligible stimuli without a closed wake claim per unit and UTC calendar "
        "month in the finished copy; returns unit, month and count only.",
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
_SERIES_OWNER = "79582676124b3f0f69c3"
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
_WAKE = "nora.memory.adapters.wake_claims"
WAKE_SITES: dict[Site, tuple[str, str]] = {
    Site(_WAKE, "spent_triggers", "4ca434d4783648219b42"): (
        "df087d74d7b00c058e0f",
        "Reads pass, rule, room and settlement time of the named unit's closed wake claims, "
        "only under the braked rules with a waiting stimulus and each back to the local midnight "
        "and cooldown before its oldest one; keys and times only.",
    ),
}
#: The act check records the verdict
#: and authority state already used by the act check. The wake and edit owners changed around
#: their pinned reads, which keep their statements.
REVIEWED_OWNER_CHANGES: dict[Site, str] = {
    Site("evals.journey_graph", "JourneyGraph._act",
         "c88d066ee3f1f6cb7ef1"): "cf98ccd6b18467a2d719",
    Site(_WAKE, "wake_history", "08be5c9fd2cb6563929c"): "b5429b3dd7486b61a118",
    Site(_WAKE, "wake_history", "65a87d5bb5dfb3c0713d"): "b5429b3dd7486b61a118",
    Site("nora.infra.sql.audit", "SqlRecordStore.append_edit",
         "5dfd277b4e165e297d59"): "556865b432ee8264e7d7",
    # The expiry read is the same; the absence written after it also stores its coverage.
    Site("nora.infra.sql.rollups", "SqlRollupStore.append_absence",
         "16ca47c22fabf9080526"): "727127a14e7f142e7a05",
}
REVIEWED_SITES = BACKFILL_SITES | AS_OF_SITES | SERIES_SITES | WAKE_SITES


def require_reviewed_read(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    """The site is listed, its function is unchanged since review and its pin says so."""
    owner, proof = REVIEWED_SITES[site]
    assert node_fingerprint(site.module, site.symbol, load) == owner == entry["owner"], site
    assert entry["proof"] == proof, site
    if site in AS_OF_SITES | SERIES_SITES:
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
