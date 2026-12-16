"""The backfill clone's bookkeeping reads and the replay as-of reads, admitted site by site.

Each admitted site names its statement and the fingerprint of the function that owns it, so
any edit to that function fails the gate until the site is reviewed and pinned again.
"""

from collections import Counter
from collections.abc import Callable

from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site

#: The excuse a backfill bookkeeping read carries when the scanner sees no guard.
BACKFILL_EXCUSE = "backfill-bookkeeping"
BACKFILL_MODULES = frozenset({"nora.subject.backfill", "nora.subject.backfill_state"})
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
        "f893a88d40b6b95e9822",
        "Lists the pass ids of the unit's wake claims a dead process left claimed, to park "
        "or release them; returns ids only.",
    ),
    Site(_STATE, "resume_at", "6791286f729ca52fec94"): (
        "c5f2e893cc26c97c48ca",
        "Reads the unit's cursor and its latest wake claim time to resume; returns two times.",
    ),
    Site(_STATE, "require_no_future_debriefs", "1ed27169d216f7278373"): (
        "d2e7c34c8655a740062f",
        "Counts the unit's unsettled debrief obligations created after the replay start, to "
        "refuse the run; returns one count.",
    ),
    Site(_STATE, "unsettled_units", "92aee758f7b45c29f2c2"): (
        "0eea9db4761ae375a5f4",
        "Lists other units with a wake claim in flight or an unruled partial, so a unit "
        "switch waits for settled state; returns unit names only.",
    ),
    Site(_STATE, "wrote", "5004622d2346785a3b28"): (
        "89ae36ef9196beeb254a",
        "Tests whether a pass left any row of its own in the unit; returns one yes or no.",
    ),
    Site(_STATE, "wrote", "71982baac022075dba40"): (
        "89ae36ef9196beeb254a",
        "Tests whether a pass left any row of its own in the unit; returns one yes or no.",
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
#: Unchanged SQL with reviewed owner changes: narrower retry filters or recording the verdict
#: and authority state already used by the act check.
REVIEWED_OWNER_CHANGES: dict[Site, str] = {
    Site("evals.journey_graph", "JourneyGraph._act",
         "c88d066ee3f1f6cb7ef1"): "cf98ccd6b18467a2d719",
    Site("nora.memory.adapters.debrief_store", "SqlDebriefStore.pending_retries",
         "a5f3b153602f8bfd0555"): "2e0cdee515ac523c9314",
}
REVIEWED_SITES = BACKFILL_SITES | AS_OF_SITES


def require_reviewed_read(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    """The site is listed, its function is unchanged since review and its pin says so."""
    owner, proof = REVIEWED_SITES[site]
    assert node_fingerprint(site.module, site.symbol, load) == owner == entry["owner"], site
    assert entry["proof"] == proof, site
    if site in AS_OF_SITES:
        assert entry["guard"] == "guarded", site
    elif entry["guard"] != "guarded":
        assert entry["guard"] == "excused" and entry["excuse"] == BACKFILL_EXCUSE, site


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
        assert entry.get("excuse") != BACKFILL_EXCUSE, site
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
