#!/usr/bin/env python3
"""Identifier detector CLI and public facade for `.githooks/` (stdlib only).

Three exit codes: 0 PASS, 1 FAIL, 2 ERROR. Core logic lives in `scripts/pii/`.
"""

from __future__ import annotations

import os
import subprocess
import sys

# Avoid writing __pycache__ into the worktree or reading a planted shared cache.
sys.dont_write_bytecode = True
sys.pycache_prefix = os.path.join(os.devnull, "nora-pii-no-pycache")

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from pii import git_ops as _git_ops  # noqa: E402
from pii import lists as _lists  # noqa: E402
from pii import modes as _modes  # noqa: E402
from pii import normalise as _normalise  # noqa: E402
from pii import report as _report  # noqa: E402
from pii import scanner as _scanner  # noqa: E402
from pii import shapes as _shapes  # noqa: E402
from pii.git_ops import (  # noqa: E402
    BlobJob,
    Change,
    GitError,
    Report,
    _capped,
    _context_from,
    _coords_findings,
    _decl_lines,
    _denylist_in_unreadable,
    _line_diff,
    base_within,
    carried_declarations,
    declared_context,
    display_path,
    env_acks,
    git,
    judge_blob,
    load_context,
    parse_raw_z,
    path_findings,
    read_objects,
    replay_acks,
    rev_exists,
    tracking_tips,
    trailer_acks,
)
from pii.lists import (  # noqa: E402
    _ALNUM_TOKEN,
    _ORG_TOKEN,
    _PROBES,
    _PROJECT_DOMAIN,
    _PROJECT_EMAIL,
    _PROJECT_RX,
    _PROJECT_TOKENS,
    ALLOW_KINDS,
    DEFAULT_KEEP_PHRASES,
    DEFAULT_PSEUDONYMS,
    KINDS,
    MAX_DECL_FILES,
    Allowlist,
    AllowlistError,
    Denylist,
    DenylistError,
    _load_denylist_file,
    _private_lines,
    _tokens_of,
    breadth_probes,
    keep_phrase_pattern,
    load_denylist,
    load_private_lists,
    normalise_key,
    parse_allowlist,
    parse_denylist,
    phone_forms,
    placeholder_values,
    too_broad,
)
from pii.modes import (  # noqa: E402
    _batch_diffs,
    _changes_from,
    _current_branch,
    _ident_findings,
    _mode_message,
    _mode_staged,
    _outcome,
    _tag_chain,
    _upstream_remote,
    baseline,
    extra_headers,
    ls_remote,
    message_findings,
    mode_declare_coords,
    mode_message,
    mode_push,
    mode_staged,
    mode_tree,
    ref_findings,
    remote_has,
    scan_commits,
    with_confirmed_declarations,
)
from pii.normalise import (  # noqa: E402
    _B64_TOKEN,
    _HEX_TOKEN,
    _INVISIBLE,
    _MATCH_FOLD,
    _SPELLED_AT,
    _SPELLED_DOT,
    ACK_TRAILER,
    ALLOWLIST_PATH,
    DECODE_MAX,
    DECODE_PUSH_MAX,
    DEFAULT_DENYLIST,
    EMPTY_TREE,
    ERROR,
    FAIL,
    LAYER_BYTES,
    LAYER_SEGMENTS,
    MAX_BYTES,
    PASS,
    PLACEHOLDER_SOURCE,
    PROJECT_EMAIL_DOMAINS,
    PROJECT_IDENTITY,
    PUSH_MAX,
    ConfigError,
    Finding,
    _b64_texts,
    _decode,
    _decode_work,
    _env_int,
    _hex_texts,
    _json_unescape,
    _match_fold_table,
    _readable,
    _strip_marks,
    _unquote_plus,
    b64_canonical,
    decoded_layers,
    digits_of,
    finding_id,
    mask,
    match_view,
    normalise_line,
    normalise_text,
)
from pii.report import (  # noqa: E402
    _gitdir,
    _record_used_acks,
    _write_ack_trailers,
    apply_acks,
    emit,
    verdict,
    write_inventory,
)
from pii.scanner import (  # noqa: E402
    LineIndex,
    Scanner,
    Spans,
    TextScan,
    _match_tokens,
)
from pii.shapes import (  # noqa: E402
    _BUDGET,
    _DATEISH,
    _DMS,
    _GEO_WORDS,
    _ID_WORDS,
    _ISO6709,
    _JID_DOMAINS,
    _JID_DOMAINS_SET,
    _KNOWN_PUBLIC_UUIDS,
    _NUM_TOKEN,
    _OLC_ALPHA,
    _PHONE_BARE,
    _PHONE_WORDS,
    _PLACE_WORDS,
    _PLACEHOLDER_DOMAINS,
    _PLACEHOLDER_TLDS,
    _PLUS,
    _PUSH_DECODED,
    _ROLE_LOCALS,
    _SHAPES,
    _SIGNAL_URLSAFE,
    _UUID_NODASH,
    CELL_DEG,
    DECODE_SECONDS,
    EMAIL_RX,
    MAX_CLUSTER_ROWS,
    MAX_MEMBERS,
    CoordResult,
    DecodeError,
    _bounded,
    _expand,
    _in_lat,
    _in_lng,
    _line_candidates,
    _pair,
    _plus_decode,
    _png_chunks,
    _shape_placeholder,
    _spend,
    _tiff_has_gps,
    _utf16_text,
    coords_digest,
    expand_binary,
    extract_strings,
    media_has_gps,
    placeholder_digits,
    placeholder_email,
    placeholder_hex,
    readable_spellings,
    scan_coords,
    spellings_of,
)

__all__ = [
    "ACK_TRAILER",
    "ALLOWLIST_PATH",
    "ALLOW_KINDS",
    "CELL_DEG",
    "DECODE_MAX",
    "DECODE_PUSH_MAX",
    "DECODE_SECONDS",
    "DEFAULT_DENYLIST",
    "DEFAULT_KEEP_PHRASES",
    "DEFAULT_PSEUDONYMS",
    "EMAIL_RX",
    "EMPTY_TREE",
    "ERROR",
    "FAIL",
    "KINDS",
    "LAYER_BYTES",
    "LAYER_SEGMENTS",
    "MAX_BYTES",
    "MAX_CLUSTER_ROWS",
    "MAX_DECL_FILES",
    "MAX_MEMBERS",
    "PASS",
    "PLACEHOLDER_SOURCE",
    "PROJECT_EMAIL_DOMAINS",
    "PROJECT_IDENTITY",
    "PUSH_MAX",
    "_ALNUM_TOKEN",
    "_B64_TOKEN",
    "_BUDGET",
    "_DATEISH",
    "_DMS",
    "_GEO_WORDS",
    "_HEX_TOKEN",
    "_ID_WORDS",
    "_INVISIBLE",
    "_ISO6709",
    "_JID_DOMAINS",
    "_JID_DOMAINS_SET",
    "_KNOWN_PUBLIC_UUIDS",
    "_MATCH_FOLD",
    "_NUM_TOKEN",
    "_OLC_ALPHA",
    "_ORG_TOKEN",
    "_PHONE_BARE",
    "_PHONE_WORDS",
    "_PLACEHOLDER_DOMAINS",
    "_PLACEHOLDER_TLDS",
    "_PLACE_WORDS",
    "_PLUS",
    "_PROBES",
    "_PROJECT_DOMAIN",
    "_PROJECT_EMAIL",
    "_PROJECT_RX",
    "_PROJECT_TOKENS",
    "_PUSH_DECODED",
    "_ROLE_LOCALS",
    "_SHAPES",
    "_SIGNAL_URLSAFE",
    "_SPELLED_AT",
    "_SPELLED_DOT",
    "_UUID_NODASH",
    "Allowlist",
    "AllowlistError",
    "BlobJob",
    "Change",
    "ConfigError",
    "CoordResult",
    "DecodeError",
    "Denylist",
    "DenylistError",
    "Finding",
    "GitError",
    "LineIndex",
    "Report",
    "Scanner",
    "Spans",
    "TextScan",
    "_b64_texts",
    "_batch_diffs",
    "_bounded",
    "_capped",
    "_changes_from",
    "_context_from",
    "_coords_findings",
    "_current_branch",
    "_decl_lines",
    "_decode",
    "_decode_work",
    "_denylist_in_unreadable",
    "_env_int",
    "_expand",
    "_git_ops",
    "_gitdir",
    "_hex_texts",
    "_ident_findings",
    "_in_lat",
    "_in_lng",
    "_json_unescape",
    "_line_candidates",
    "_line_diff",
    "_lists",
    "_load_denylist_file",
    "_main_fail_closed",
    "_match_fold_table",
    "_match_tokens",
    "_mode_message",
    "_mode_staged",
    "_modes",
    "_normalise",
    "_outcome",
    "_pair",
    "_plus_decode",
    "_png_chunks",
    "_private_lines",
    "_readable",
    "_record_used_acks",
    "_report",
    "_scanner",
    "_shape_placeholder",
    "_shapes",
    "_spend",
    "_strip_marks",
    "_tag_chain",
    "_tiff_has_gps",
    "_tokens_of",
    "_unquote_plus",
    "_upstream_remote",
    "_utf16_text",
    "_write_ack_trailers",
    "apply_acks",
    "b64_canonical",
    "base_within",
    "baseline",
    "breadth_probes",
    "carried_declarations",
    "configure",
    "coords_digest",
    "declared_context",
    "decoded_layers",
    "digits_of",
    "display_path",
    "emit",
    "env_acks",
    "expand_binary",
    "extra_headers",
    "extract_strings",
    "finding_id",
    "git",
    "judge_blob",
    "keep_phrase_pattern",
    "load_context",
    "load_denylist",
    "load_private_lists",
    "ls_remote",
    "main",
    "mask",
    "match_view",
    "media_has_gps",
    "message_findings",
    "mode_declare_coords",
    "mode_message",
    "mode_push",
    "mode_staged",
    "mode_tree",
    "normalise_key",
    "normalise_line",
    "normalise_text",
    "parse_allowlist",
    "parse_denylist",
    "parse_raw_z",
    "path_findings",
    "phone_forms",
    "placeholder_digits",
    "placeholder_email",
    "placeholder_hex",
    "placeholder_values",
    "read_objects",
    "readable_spellings",
    "ref_findings",
    "remote_has",
    "replay_acks",
    "rev_exists",
    "scan_commits",
    "scan_coords",
    "spellings_of",
    "subprocess",
    "too_broad",
    "tracking_tips",
    "trailer_acks",
    "verdict",
    "with_confirmed_declarations",
    "write_inventory",
]


def configure() -> None:
    """Reload byte and commit limits from environment variables."""
    global MAX_BYTES, PUSH_MAX, DECODE_MAX, DECODE_PUSH_MAX
    _normalise.configure()
    MAX_BYTES = _normalise.MAX_BYTES
    PUSH_MAX = _normalise.PUSH_MAX
    DECODE_MAX = _normalise.DECODE_MAX
    DECODE_PUSH_MAX = _normalise.DECODE_PUSH_MAX


def _dispatch_mode(mode: str, argv: list[str], deny: Denylist) -> Report | int:
    if mode == "staged":
        rep = mode_staged(deny)
        apply_acks(rep.findings, env_acks() | replay_acks())
        _record_used_acks(rep)
        return rep
    if mode == "message":
        rep = mode_message(deny, argv[2])
        with open(argv[2], encoding="utf-8", errors="surrogateescape") as fh:
            own = trailer_acks(fh.read())
        apply_acks(rep.findings, env_acks() | own)
        if verdict(rep) == PASS:
            _write_ack_trailers(argv[2], rep)
        return rep
    if mode == "push":
        # pre-push passes <remote name> <remote url>; ask the remote URL.
        url = argv[3] if len(argv) > 3 else (argv[2] if len(argv) > 2 else None)
        return mode_push(deny, sys.stdin.read().splitlines(), url)
    if mode == "commits":
        shas = [git("rev-parse", "--verify", f"{c}^{{commit}}").decode().strip() for c in argv[2:]]
        return scan_commits(deny, shas)
    if mode == "tree":
        args, rev, inventory = argv[2:], "HEAD", None
        i = 0
        while i < len(args):
            if args[i] == "--inventory":
                inventory = args[i + 1]
                i += 2
                continue
            if not args[i].startswith("--"):
                rev = args[i]
            i += 1
        rep = mode_tree(deny, rev, "--allowlist-from-worktree" in args)
        if inventory:
            write_inventory(rep, inventory, rev)
            print(f"pii tree: inventory written ({len(rep.findings)} findings)", file=sys.stderr)
            return verdict(rep)
        return rep
    print(f"pii: unknown mode {mode!r}", file=sys.stderr)
    return ERROR


def main(argv: list[str]) -> int:
    import time

    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        print(
            "usage: pii_scan.py staged | message <file> | push (stdin) | commits <sha>... | "
            "tree [<rev>] [--allowlist-from-worktree] [--inventory <out.tsv>] | "
            "declare-coords <path>"
        )
        return ERROR
    mode = argv[1]
    t0 = time.monotonic()
    try:
        configure()
    except ConfigError as exc:
        rep = Report(
            findings=[Finding("ERROR", "config", "<env>", 0, "", "", ackable=False, note=str(exc))]
        )
        return emit(rep, mode, time.monotonic() - t0)
    if mode == "declare-coords":
        return mode_declare_coords(argv[2])
    deny, err, notice = load_denylist()
    if notice:
        print(notice, file=sys.stderr)
    if err is not None:
        return emit(Report(findings=[err]), mode, time.monotonic() - t0)
    if deny is None:
        return ERROR
    try:
        result = _dispatch_mode(mode, argv, deny)
    except (GitError, OSError, AllowlistError) as exc:
        result = Report(
            findings=[
                Finding("ERROR", "scanner", "<pii_scan>", 0, "", "", ackable=False, note=str(exc))
            ]
        )
    if isinstance(result, int):
        return result
    return emit(result, mode, time.monotonic() - t0)


def _main_fail_closed(argv: list[str]) -> int:
    """Turn any exception into ERROR (2), never FAIL (1) or PASS (0)."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001 - catch everything to fail closed
        print(
            f"pii: ERROR — the scanner crashed ({type(exc).__name__}: {exc}); nothing was judged",
            file=sys.stderr,
        )
        return ERROR


if __name__ == "__main__":
    raise SystemExit(_main_fail_closed(sys.argv))
