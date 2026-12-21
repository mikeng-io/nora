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
    "nora.memory.adapters.cutover_evidence",
    "nora.memory.adapters.cutover_import",
    "nora.memory.adapters.cutover_import_io",
    "nora.memory.adapters.cutover_reminders",
    "nora.memory.adapters.cutover_withdrawals",
    "nora.subject.backfill",
    "nora.subject.backfill_state",
})
_EVIDENCE, _IMPORT, _IMPORT_IO, _REMINDERS, _WITHDRAWALS, _DRIVER, _STATE = sorted(BACKFILL_MODULES)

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
    Site(_IMPORT, "_check_source_wakes", "7777dec7cbc54ac484bd"): (
        "660a4227e0e07783f2bb",
        "Lists unit, pass_id and claimant of in-flight wake claims in the finished copy to "
        "refuse an unsettled cutover import; returns claim keys only.",
    ),
    Site(_IMPORT, "_check_source_wakes", "f6e093f1732e0643f8ca"): (
        "660a4227e0e07783f2bb",
        "Lists distinct unit and pass_id of parked wake claims in the finished copy to detect "
        "unruled partial wakes before cutover import; returns pass keys only.",
    ),
    Site(_IMPORT, "_count_production_and_skipped", "49c2e0ab5e01b1525cf9"): (
        "4e5d9982d46256ca38c6",
        "Checks whether a production table has any row in the finished copy before streaming "
        "primary-key counts; returns a single 1/None probe.",
    ),
    Site(_IMPORT, "_count_production_and_skipped", "82d839978fd58c3217b5"): (
        "4e5d9982d46256ca38c6",
        "Counts matching primary-key batches on target for production tables during offline "
        "cutover import; returns one integer count per batch.",
    ),
    Site(_IMPORT, "_count_production_and_skipped", "f673ed256c119a0d995a"): (
        "4e5d9982d46256ca38c6",
        "Reads the circle, place and unit keys target holds for a batch of circles during "
        "offline cutover import; returns keys only.",
    ),
    Site(_IMPORT, "_pair_social_copies", "65ddec7be417dd05bc12"): (
        "d64e6063918ffd00d1c4",
        "Probes target social tables by (unit, graph_id) batches to skip identical copies "
        "without loading rows; returns keys only.",
    ),
    Site(_IMPORT, "_pair_social_copies", "a0bd29a8548ac790e879"): (
        "d64e6063918ffd00d1c4",
        "Fetches only target social rows that match unmatched source natural keys and keeps a "
        "digest of each to pair random multi-unit social copy ids; offline cutover only.",
    ),
    Site(_IMPORT, "_pair_social_copies", "ba20841578455e472e9d"): (
        "d64e6063918ffd00d1c4",
        "Reads source item-about edges only for translated social source ids to recompute "
        "their edge ids; returns edge keys only.",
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
    Site(_IMPORT, "_read_unworked_stimuli", "2d758021401694d95ae6"): (
        "94bb467bee67b7302c8d",
        "Counts wake-eligible stimuli without a closed wake claim per unit, UTC month, "
        "revocation state and trigger labels; returns counts and labels only.",
    ),
    Site(_IMPORT, "_scan_copy_tables", "cab3b69164ec64c5289d"): (
        "1bf62a8383c017b0769b",
        "Probes target copy tables by primary-key batches to refuse target_conflict before "
        "writing; returns at most one conflicting key.",
    ),
    Site(_IMPORT, "_scan_derived_tables", "457311102961ba790941"): (
        "cf730db79b9564810823",
        "Probes target entity rows only for source key batches to verify pointer agreement; "
        "returns pointer metadata columns only.",
    ),
    Site(_IMPORT, "_scan_derived_tables", "aa9889bc6dbf6a7ac814"): (
        "cf730db79b9564810823",
        "Probes target edge rows only for non-rebuilt source key batches to verify about-edge "
        "agreement; returns edge key and endpoint columns only.",
    ),
    Site(_IMPORT, "_refuse_deleted_audit", "e6e7eb48797c14621c9c"): (
        "8aeaae42571e05cfb19a",
        "Reads whether production's row history holds the deletion of each audit row the "
        "import would copy; returns row keys only.",
    ),
    Site(_IMPORT, "_select_named_audit_rows", "1d29838721bff967366d"): (
        "430da9f3ff349f06c50a",
        "Probes target audit tables by matched primary keys to detect conflicts; returns id, "
        "unit and graph_id only.",
    ),
    Site(_IMPORT, "_select_named_audit_rows", "3b96b942006523c5ce96"): (
        "430da9f3ff349f06c50a",
        "Reads only source audit rows named by unresolved staged graph references during "
        "offline cutover import; never reaches a model.",
    ),
    Site(_IMPORT, "_select_named_audit_rows", "baecb8ad5443717ce86c"): (
        "430da9f3ff349f06c50a",
        "Anti-joins staged target temp refs against target registry to find candidate named "
        "audit keys; returns (unit, ref_id) pairs only.",
    ),
    Site(_IMPORT_IO, "_collect_and_assign_history_ids", "0ace22877352b7b91792"): (
        "717ad983ced4a05b1f51",
        "Reads source row_history id and superseded_by only for staged row keys via "
        "idx_row_history_key; returns history keys only, no image payloads.",
    ),
    Site(_IMPORT_IO, "_collect_and_assign_history_ids", "22eba2ef0d831e075226"): (
        "717ad983ced4a05b1f51",
        "Inserts collected source history ids into the transaction-local temp table on "
        "target; offline cutover bookkeeping only.",
    ),
    Site(_IMPORT_IO, "_collect_and_assign_history_ids", "508a1e73ae12d0c4a1cc"): (
        "717ad983ced4a05b1f51",
        "Updates target sequence ids in the transaction-local history id temp table; offline "
        "cutover bookkeeping only.",
    ),
    Site(_IMPORT_IO, "_collect_and_assign_history_ids", "6a9a9c0b3af612485a0a"): (
        "717ad983ced4a05b1f51",
        "Streams staged history keys from the transaction-local temp table in bounded "
        "batches; returns table_name and orig_key only.",
    ),
    Site(_IMPORT_IO, "_read_missing_evidence", "3b96b942006523c5ce96"): (
        "05e68944ce8071142c23",
        "Reads only source evidence rows absent from target to compute tombstone content "
        "digests and occurred_at; offline cutover only.",
    ),
    Site(_IMPORT_IO, "_registry_rows", "f25df34d6cc309ecb8ae"): (
        "8b1ac61e084ae738be31",
        "Reads source registry metadata only for a batch of staged keys, to copy an owned "
        "entry, write a tombstone or compare a reference; offline cutover only.",
    ),
    Site(_IMPORT_IO, "advance_sequences", "a6375437db434308b45b"): (
        "3b02d36291abd08ce608",
        "Reads the maximum integer id of each imported sequence table inside the cutover "
        "import transaction to advance its Postgres sequence; returns one integer per table.",
    ),
    Site(_IMPORT_IO, "analyze_temp_tables", "58b3353efb8c068c2ea9"): (
        "0d35a156c1da989e0acd",
        "Collects planner statistics for the transaction-local staging tables; returns "
        "nothing.",
    ),
    Site(_IMPORT_IO, "check_existing_references", "32fb1ca2743cc5c3fa14"): (
        "4b8599611b2599d30d94",
        "Joins staged references against target registry to refuse an id that names another "
        "kind or table of row; returns registry keys, kind and table only.",
    ),
    Site(_IMPORT_IO, "create_temp_tables", "a8e5d6e0237239eae070"): (
        "2be4ae1970e82c9e2f02",
        "Creates transaction-scoped ON COMMIT DROP staging temp tables on the target "
        "connection for bounded-memory cutover import.",
    ),
    Site(_IMPORT_IO, "keyset_batches", "391af846f5c0935a1b81"): (
        "fac2810336c66b196a60",
        "Streams presence_places rows in bounded ordered batches during offline cutover "
        "import; never reaches a model.",
    ),
    Site(_IMPORT_IO, "keyset_batches", "6af29f5881d202398b70"): (
        "fac2810336c66b196a60",
        "Streams source table rows or primary keys in bounded keyset batches during offline "
        "cutover import; never reaches a model.",
    ),
    Site(_IMPORT_IO, "read_row_count", "ccb11d2f83b3fb1ad9ac"): (
        "fc739f22b054c1250644",
        "Counts rows per table (or filtered rebuilt edges) during offline cutover import for "
        "the per-rule report; returns one integer.",
    ),
    Site(_IMPORT_IO, "resolve_missing_refs", "344dd47855e7e29f23ee"): (
        "b3a9dfb57e42f1a62b45",
        "Anti-joins staged references against target registry in bounded batches to find "
        "those absent from target; returns unit, ref_id and the staging tables only.",
    ),
    Site(_IMPORT_IO, "stage_metadata", "1f9ab30fa1129744df59"): (
        "eacf302c25eaa5c76edd",
        "Stages copied row registry owner keys into the target temp table; keys only.",
    ),
    Site(_IMPORT_IO, "stage_metadata", "bb3a3c4288e69a4a0148"): (
        "eacf302c25eaa5c76edd",
        "Stages copied row history keys into the target temp table; keys only.",
    ),
    Site(_IMPORT_IO, "stage_metadata", "bc22f1b50d8dcd6bf542"): (
        "eacf302c25eaa5c76edd",
        "Stages typed graph reference keys into the target temp table; keys only.",
    ),
    Site(_IMPORT_IO, "write_history", "b927b55399d50bf257ba"): (
        "1807a68ed381ebe3cb51",
        "Reads source row_history images by primary key only for staged imported rows in "
        "bounded batches to renumber and copy history into target; offline cutover only.",
    ),
    Site(_IMPORT_IO, "write_imported_tables", "86681aae4ff911f0e0ed"): (
        "6f385e19f4ffad3b03e5",
        "Reads selected source audit rows by primary key in bounded batches to insert into "
        "target; offline cutover only.",
    ),
    Site(_IMPORT_IO, "write_imported_tables", "e69849ba3346f9bb77d7"): (
        "6f385e19f4ffad3b03e5",
        "Reads only staged non-target entity and edge rows from source by (unit, id) batches "
        "to insert into target; offline cutover only.",
    ),
    Site(_IMPORT_IO, "write_owned_registry", "ad2e1ffdea8b30912fff"): (
        "900f5f502639a7add6d7",
        "Joins staged owned registry keys against target registry to refuse target_conflict "
        "before inserting; returns at most one conflicting key.",
    ),
    Site(_EVIDENCE, "_held", "6235e7c53bf8d0c0ab88"): (
        "dbc9a179b5da502ed263",
        "Reads, by primary key, the unit, graph id and hidden flag production holds for a "
        "batch of the finished copy's items, to tell hidden from gone; returns no content.",
    ),
    Site(_EVIDENCE, "_images", "59736359e84408407695"): (
        "6f860acf9a1d2faa7e4c",
        "Reads, for cited derived rows, only the fields that say what each was made from "
        "(digest, member ids or native key), from the finished copy's row or its last "
        "history; returns ids only.",
    ),
    Site(_EVIDENCE, "_images", "fe2f85a47577f649a449"): (
        "6f860acf9a1d2faa7e4c",
        "Reads, for cited derived rows, only the fields that say what each was made from "
        "(digest, member ids or native key), from the finished copy's row or its last "
        "history; returns ids only.",
    ),
    Site(_EVIDENCE, "_hidden_before_it_went", "f70e4bbf3c50c2f87c38"): (
        "c9b8c3edd4b1c1609e2d",
        "Reads, from both sides' row history, only the key, unit, graph id, message id and "
        "post of each cited original neither side still holds; returns ids only.",
    ),
    Site(_EVIDENCE, "_pruned_in_copy", "92b516ee3df395a70c6b"): (
        "05188f93676dc377b330",
        "Reads, from the finished copy's row history, only the key, unit, graph id, message "
        "id and post of each original it deleted; returns ids only.",
    ),
    Site(_EVIDENCE, "_withdrawn_gone", "3ff351076f5bd66f1b82"): (
        "cad8ec6cc07aaabd77d4",
        "Reads, from both sides' row history, which of the given keys were ever hidden; "
        "returns keys only.",
    ),
    Site(_EVIDENCE, "_every_member", "3a72f155fb8072c3cc63"): (
        "c69a648d723b985b6f5a",
        "Reads the member ids each cited exchange held, from the finished copy's row and "
        "every version of its history; returns ids only.",
    ),
    Site(_EVIDENCE, "_every_member", "c7a2cebdfdd4cd4167d4"): (
        "c69a648d723b985b6f5a",
        "Reads the member ids each cited exchange held, from the finished copy's row and "
        "every version of its history; returns ids only.",
    ),
    Site(_EVIDENCE, "_fold_keys", "3176768359ea3b46f275"): (
        "edb2f3949631cd527989",
        "Reads the fold key (platform, account, room, thread, kind and object) of withdrawn "
        "observations and of cited object states, held in the finished copy or recorded in its "
        "history; returns ids only.",
    ),
    Site(_EVIDENCE, "_fold_keys", "c201f1e771ebdf6e2c9c"): (
        "edb2f3949631cd527989",
        "Reads the fold key (platform, account, room, thread, kind and object) of withdrawn "
        "observations and of cited object states, held in the finished copy or recorded in its "
        "history; returns ids only.",
    ),
    Site(_EVIDENCE, "_key_moved", "f412c306049a5e832a67"): (
        "ebf930102467e18c42b9",
        "Reads which graph id production's row holds under each cited aggregate's native key, "
        "so a mark on a key given to another row is not taken for the cited one; returns ids "
        "only.",
    ),
    Site(_EVIDENCE, "_readable", "e7f5882fff7f124968c2"): (
        "876fa834343993e60451",
        "Reads whether production may still show each cited item, under the read and "
        "revocation guards; returns ids and a yes/no.",
    ),
    Site(_EVIDENCE, "_removed", "d2364d861a4c870a822d"): (
        "e1a91de22b2d2e2d460a",
        "Reads, from the row history, when each missing row was removed and whether it was "
        "hidden by then; returns keys, times and a yes/no.",
    ),
    Site(_EVIDENCE, "_unsent", "886248e5bc10a5d39c8c"): (
        "354cb265710802d677f3",
        "Reads the ids of messages someone deleted on their platform, from the history of "
        "the deletion records; returns ids only.",
    ),
    Site(_EVIDENCE, "_withdrawn_posts", "7eaf0d591026c81263e9"): (
        "381d52a6fce7a745ddf2",
        "Reads which posts were taken down or hidden, from the history of their state rows;"
        " returns network and item ids only.",
    ),
    Site(_REMINDERS, "_open_intentions", "ef12a3a059ce3ad9a964"): (
        "0457ebadd93534c25101",
        "Reads the schedule, place and person of each open intention a read may show, to "
        "match it with production's reminders; returns no wording.",
    ),
    Site(_REMINDERS, "_revise", "0b078c0b486a888b0457"): (
        "6b78461cf3a997592213",
        "Reads one intention it has matched, and the live edges from it, to write its "
        "revision in the same unit; returns nothing.",
    ),
    Site(_REMINDERS, "_revise", "485f68319703583386b2"): (
        "6b78461cf3a997592213",
        "Reads one intention it has matched, and the live edges from it, to write its "
        "revision in the same unit; returns nothing.",
    ),
    Site(_REMINDERS, "_starts_there", "97fd40fb6c6d127c8775"): (
        "2522c2bb6f142c1f012a",
        "Reads the schedule of one matched open intention, to see whether it already starts"
        " at production's next occurrence.",
    ),
    Site(_REMINDERS, "_deleted_open", "a3cde15c2ede93ddf442"): (
        "21f488851b68ea6051aa",
        "Reads the schedule, place and person of intention tombstones from their history, so "
        "that no promise is made again from them; returns no wording.",
    ),
    Site(_REMINDERS, "_hidden_open", "a6621dbed5d97ba82125"): (
        "d011591d9f363178a1ef",
        "Reads the schedule, place and person of open intentions a read may no longer show, "
        "to end them and so that no promise is made again from them; returns no wording.",
    ),
    Site(_REMINDERS, "settle_reminders", "371387d0d47aa166f985"): (
        "a9b160717f5607e8095b",
        "Reads whether this step has already written an intention, to refuse a database it "
        "settled; returns yes or no.",
    ),
    Site(_REMINDERS, "settle_reminders", "af907d8b442d2dac9035"): (
        "a9b160717f5607e8095b",
        "Reads whether this step has already written an intention, to refuse a database it "
        "settled; returns yes or no.",
    ),
    Site(_WITHDRAWALS, "_evidence_tables", "72a86d46f6b730ed73ed"): (
        "180e69e9d9c68f0d636f",
        "Names the table of each cited id from the registry; returns ids and table names "
        "only.",
    ),
    Site(_WITHDRAWALS, "_settle_unit", "d0badfc763106cf31cda"): (
        "4ffc220d7371d6bef9c8",
        "Lists the ids of the unit's revoked claims, so that each counts as hidden already;"
        " returns ids only.",
    ),
    Site(_WITHDRAWALS, "_topic_ground", "0672c1b708c13f543b2b"): (
        "1e9175652e8ed77cfbb6",
        "Reads the ids at both ends of live `about` edges to topics a model named, to judge "
        "whether anything readable is left about a topic; returns ids only.",
    ),
    Site(_WITHDRAWALS, "settle_withdrawals", "2181e1e575950ff15156"): (
        "d46aa8cd63efdee05fc9",
        "Lists the units that hold intentions, to settle them one by one; returns unit "
        "names only.",
    ),
    Site(_WITHDRAWALS, "settle_withdrawals", "d4dfa5ef58bae2a7e0b9"): (
        "d46aa8cd63efdee05fc9",
        "Lists the units that hold claims, to settle them one by one; returns unit names "
        "only.",
    ),
    Site(_WITHDRAWALS, "settle_withdrawals", "a520433b237067cf7ba1"): (
        "d46aa8cd63efdee05fc9",
        "Lists the units that hold topics, to settle them one by one; returns unit names "
        "only.",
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
         "5dfd277b4e165e297d59"): "c516fe303d59d925d727",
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
