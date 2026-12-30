"""Git subprocess plumbing, blob judging, declaration loading, and ack parsing."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field

from pii import normalise as _normalise
from pii.lists import (
    MAX_DECL_FILES,
    Allowlist,
    AllowlistError,
    parse_allowlist,
    placeholder_values,
)
from pii.normalise import (
    ACK_TRAILER,
    ALLOWLIST_PATH,
    PLACEHOLDER_SOURCE,
    Finding,
    _decode,
    finding_id,
    mask,
    normalise_line,
    normalise_text,
)
from pii.scanner import Scanner
from pii.shapes import (
    _GEO_WORDS,
    DecodeError,
    expand_binary,
    extract_strings,
    media_has_gps,
    readable_spellings,
    scan_coords,
    spellings_of,
)

# --------------------------------------------------------------------------
# Git plumbing


def git(*args: str, input_bytes: bytes | None = None, check: bool = True) -> bytes:
    proc = subprocess.run(["git", *args], input=input_bytes, capture_output=True)  # noqa: S603, S607 - git by name, fixed argv
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


class GitError(Exception):
    pass


def read_objects(names: list[str]) -> dict[str, bytes | None]:
    """One `git cat-file --batch` for every object name (sha or rev:path)."""
    out: dict[str, bytes | None] = {}
    uniq = [n for n in dict.fromkeys(names) if n]
    if not uniq:
        return out
    raw = git(
        "cat-file",
        "--batch",
        input_bytes=("\n".join(uniq) + "\n").encode("utf-8", "surrogateescape"),
    )
    pos = 0
    for name in uniq:
        nl = raw.index(b"\n", pos)
        header = raw[pos:nl].decode("utf-8", "replace")
        pos = nl + 1
        if header.endswith(" missing") or header.endswith(" ambiguous"):
            out[name] = None
            continue
        size = int(header.rsplit(" ", 1)[1])
        out[name] = raw[pos : pos + size]
        pos += size + 1
    return out


def rev_exists(rev: str) -> str | None:
    argv = ["git", "rev-parse", "-q", "--verify", f"{rev}^{{commit}}"]
    p = subprocess.run(argv, capture_output=True)  # noqa: S603 - git by name, fixed argv
    if p.returncode != 0:
        return None
    return p.stdout.decode().strip() or None


@dataclass
class Change:
    path: str
    src_path: str
    new_mode: str
    new_sha: str
    old_shas: list  # per parent: sha or None (added)


def parse_raw_z(raw: bytes) -> list[tuple[str, str, str, str, str, str, str]]:
    """`git diff --raw -z` -> (old_mode, new_mode, old_sha, new_sha, status, src, dst)."""
    out = []
    parts = raw.split(b"\0")
    i = 0
    while i < len(parts) and parts[i]:
        meta = parts[i].decode()
        if not meta.startswith(":"):
            i += 1
            continue
        om, nm, osha, nsha, status = meta[1:].split(" ")
        src = parts[i + 1].decode("utf-8", "surrogateescape")
        if status[0] in "RC":
            dst = parts[i + 2].decode("utf-8", "surrogateescape")
            i += 3
        else:
            dst = src
            i += 2
        out.append((om, nm, osha, nsha, status, src, dst))
    return out


# --------------------------------------------------------------------------
# Judging one change set


@dataclass
class BlobJob:
    path: str
    mode: str
    new: bytes | None
    olds: list  # list[bytes|None] one per parent (None = absent there)
    new_path: bool = False  # added, renamed or copied: the path itself is new


@dataclass
class Report:
    findings: list = field(default_factory=list)
    notices: list = field(default_factory=list)
    scanned: int = 0

    def extend(self, other: Report) -> None:
        self.findings += other.findings
        self.notices += other.notices
        self.scanned += other.scanned


def _line_diff(new: list[str], old: list[str]) -> tuple[set[int], list[str]]:
    """Return line numbers added relative to `old` and the full list of old lines."""
    c_old = Counter(old)
    seen: Counter = Counter()
    added = set()
    for n, x in enumerate(new, 1):
        seen[x] += 1
        if seen[x] > c_old[x]:
            added.add(n)
    c_new = Counter(new)
    seen = Counter()
    removed = []
    for x in old:
        seen[x] += 1
        if seen[x] > c_new[x]:
            removed.append(x)
    return added, removed


def _coords_findings(
    path: str,
    text: str,
    raw_olds: list,
    added: set[int],
    geo: bool,
    allow: Allowlist,
    raw_path: str | None = None,
) -> list[Finding]:
    """Compare the file's location table against every parent to find new coordinates."""
    cres = scan_coords(normalise_text(text).split("\n"), geo=geo)
    if not cres.over:
        return []
    now = Counter((round(la, 5), round(ln, 5)) for _, la, ln in cres.points)
    # The RESULTING table is judged against each parent on its own: a merge of two branches that
    # each added two fixes in one place assembles a table neither parent had, so it is new unless
    # some parent already held all of it (the union of the parents would call it old).
    for o in raw_olds:
        pts = Counter(
            (round(la, 5), round(ln, 5))
            for _, la, ln in scan_coords([normalise_line(x) for x in (o or [])], geo=geo).points
        )
        if not (now - pts):
            return []
    digest = cres.digest()
    if digest in allow.coords_digest(raw_path or path):
        return []
    first = min((n for n, _, _ in cres.points if n in added), default=cres.points[0][0])
    return [
        Finding(
            "FAIL",
            "coords",
            path,
            first,
            f"rows={cres.rows} clusters={cres.clusters} max-in-one-place={cres.max_rows} "
            f"score={cres.score}",
            finding_id(path, f"<coords {digest}>"),
            note=f"a location table; declare it as `coords {path} sha256={digest}` in a PUSHED "
            "commit, or generate the fixture",
        )
    ]


def _denylist_in_unreadable(
    sc: Scanner, path: str, blob_id: str, spellings: str, olds: list
) -> list[Finding]:
    """Find denylist hits newly introduced in readable chunks of an undecodable blob."""

    def keys(t: str) -> Counter:
        return Counter((k, key) for _s, _e, k, key in sc.denylist_hits(normalise_text(t)))

    now = keys(spellings)
    new: Counter | None = None
    for old in olds or [None]:
        net = now - keys(spellings_of(old))
        new = net if new is None else (new & net)
    return [
        Finding(
            "FAIL",
            f"denylist:{kind}",
            path,
            0,
            mask(key, full=True),
            finding_id(path, f"<blob {blob_id}> denylist:{kind} {key}"),
            ackable=False,
            key=key,
            note="in what could be read of a blob that is not text",
        )
        for kind, key in sorted(new or Counter())
    ]


def path_findings(sc: Scanner, path: str) -> list[Finding]:
    """The path's own components -- directories and file name -- through the
    same denylist, normalisation and shape rules as content (so
    `people/<name>/notes.md` and `<phone>.vcf` are caught)."""
    scan = sc.scan_text(path.replace("/", " / "), "<path>", coords=False)
    shown = display_path(path, scan.findings)
    for f in scan.findings:
        f.path, f.line, f.text = shown, 0, path
        f.note = (f.note + "; " if f.note else "") + "in the file's path"
        f.fid = finding_id(shown, path, f.rule, f.key)
    return scan.findings


def display_path(path: str, hits: list | None) -> str:
    """A path is printed, recorded and shown to a model only when nothing in
    it matched; otherwise as an opaque token."""
    if not hits:
        return path
    return f"<path {hashlib.sha256(path.encode('utf-8', 'surrogateescape')).hexdigest()[:10]}>"


def _judge_special_mode(
    job: BlobJob,
    raw_path: str,
    path: str,
    allow: Allowlist,
    fallback: bool,
    file_fid: str,
    rep: Report,
) -> bool:
    """Handle gitlink, symlink, and oversized blobs; return True when judging is complete."""
    if job.mode == "160000":
        if not (allow.path_has("gitlink", raw_path) or fallback):
            rep.findings.append(
                Finding(
                    "ERROR",
                    "gitlink",
                    path,
                    0,
                    "submodule pointer",
                    file_fid,
                    note="declare it (`gitlink`) in the parent's allowlist",
                )
            )
        return True
    data = job.new or b""
    if job.mode == "120000" and not (allow.path_has("symlink", raw_path) or fallback):
        rep.findings.append(
            Finding(
                "ERROR",
                "symlink",
                path,
                0,
                "symlink",
                file_fid,
                note="a link is not the content it points at; declare it (`symlink`)",
            )
        )
        return True
    if len(data) > _normalise.MAX_BYTES and not (allow.path_has("large", raw_path) or fallback):
        rep.findings.append(
            Finding(
                "ERROR",
                "too-large",
                path,
                0,
                f"{len(data)} bytes",
                file_fid,
                note=f"over NORA_PII_MAX_BYTES={_normalise.MAX_BYTES}; declare it (`large`)",
            )
        )
        return True
    return False


def _decode_or_expand_blob(
    data: bytes,
    raw_path: str,
    path: str,
    sc: Scanner,
    allow: Allowlist,
    fallback: bool,
    blob_id: str,
    file_fid: str,
    job: BlobJob,
    rep: Report,
) -> tuple[str | None, bool, list[Finding]]:
    """Decode text or expand binary containers; return `(text, binary, unread_hits)`."""
    text, why = _decode(data)
    if text is not None:
        return text, False, []
    try:
        inner_texts, gps = expand_binary(data)
    except DecodeError as exc:
        inner_texts, gps = [], media_has_gps(data)
        rep.findings.append(
            Finding(
                "ERROR",
                "undecodable-container",
                path,
                0,
                f"{len(data)} bytes",
                file_fid,
                note=str(exc),
            )
        )
    if gps:
        rep.findings.append(
            Finding(
                "FAIL",
                "media-gps",
                path,
                0,
                "location metadata",
                file_fid,
                note="strip EXIF / ©xyz before committing",
            )
        )
    # Still scan unreadable blobs for denylist hits before returning ERROR.
    unread = _denylist_in_unreadable(
        sc, path, blob_id, readable_spellings(data, why, inner_texts), job.olds
    )
    if not (allow.path_has("binary", raw_path) or fallback):
        rep.findings += unread
        rep.findings.append(
            Finding(
                "ERROR",
                why,
                path,
                0,
                f"{len(data)} bytes",
                file_fid,
                note="could not read it as text; declare it (`binary`) and it is "
                "scanned for embedded strings",
            )
        )
        return None, True, unread
    return "\n".join(inner_texts), True, unread


def _judge_added_lines(
    text: str,
    olds: list[bytes | None],
    path: str,
    raw_path: str,
    sc: Scanner,
    allow: Allowlist,
    binary: bool,
    shapes: bool,
    blob_id: str,
    unread: list[Finding],
    rep: Report,
) -> None:
    """Scan added lines against every parent, appending net-new and coordinate findings."""
    raw_new = text.split("\n")
    raw_olds: list[list[str] | None] = []
    for old in olds:
        if old is None:
            raw_olds.append(None)
            continue
        ot, _ = _decode(old)
        if ot is None:
            try:
                ot = "\n".join(expand_binary(old)[0])
            except DecodeError:
                ot = extract_strings(old)
        raw_olds.append(ot.split("\n"))
    diffs = [_line_diff(raw_new, o or []) for o in raw_olds] or [
        (set(range(1, len(raw_new) + 1)), [])
    ]
    added = set.intersection(*[a for a, _ in diffs])
    union = sorted(set().union(*[a for a, _ in diffs]))
    scan = sc.scan_text("\n".join(raw_new[n - 1] for n in union), path, shapes=shapes, coords=False)
    for f in scan.findings:
        f.line = union[f.line - 1]

    def keys(findings, lines: set[int] | None = None) -> Counter:
        return Counter((f.rule, f.key) for f in findings if lines is None or f.line in lines)

    new_keys: Counter | None = None
    for added_p, removed_p in diffs:
        gone = (
            sc.scan_text("\n".join(removed_p), path, shapes=shapes, coords=False).findings
            if removed_p
            else []
        )
        net = keys(scan.findings, added_p) - keys(gone)
        new_keys = net if new_keys is None else (new_keys & net)
    for k in new_keys or Counter():
        fs = [f for f in scan.findings if (f.rule, f.key) == k]
        for f in [f for f in fs if f.line in added] or fs:
            if binary:
                f.line = 0
                f.fid = finding_id(path, f"<blob {blob_id}> {f.rule} {f.key}")
            rep.findings.append(f)
    have = {(f.rule, f.key) for f in rep.findings}
    rep.findings += [f for f in unread if (f.rule, f.key) not in have]

    if not binary and shapes and union:
        geo = bool(_GEO_WORDS.search(text))
        probe = scan_coords([normalise_line(raw_new[n - 1]) for n in union], geo=geo)
        if probe.points:
            rep.findings += _coords_findings(path, text, raw_olds, added, geo, allow, raw_path)


def judge_blob(job: BlobJob, sc: Scanner, allow: Allowlist, acks: set[str]) -> Report:
    rep = Report(scanned=1)
    raw_path = job.path
    pf = path_findings(sc, raw_path)
    path = display_path(raw_path, pf)
    if job.new_path:
        rep.findings += pf
    # path-exempt lifts shape and coordinate rules only; denylist hits remain hard FAILs.
    exempt = allow.path_has("path-exempt", raw_path)
    data = job.new or b""
    blob_id = hashlib.sha256(data).hexdigest()
    file_fid = finding_id(path, f"<blob {blob_id}>")
    fallback = file_fid in acks
    if _judge_special_mode(job, raw_path, path, allow, fallback, file_fid, rep):
        return rep
    text, binary, unread = _decode_or_expand_blob(
        data, raw_path, path, sc, allow, fallback, blob_id, file_fid, job, rep
    )
    if text is None:
        return rep
    shapes = not (raw_path == ALLOWLIST_PATH or exempt)
    _judge_added_lines(
        text, job.olds, path, raw_path, sc, allow, binary, shapes, blob_id, unread, rep
    )
    return rep


# --------------------------------------------------------------------------
# Context: the parent's declarations


def load_context(parent: str | None) -> tuple[Allowlist, set[str], list[Finding]]:
    errs: list[Finding] = []
    if not parent:
        return Allowlist(), set(), errs
    objs = read_objects([f"{parent}:{ALLOWLIST_PATH}", f"{parent}:{PLACEHOLDER_SOURCE}"])
    return _context_from(
        objs.get(f"{parent}:{ALLOWLIST_PATH}"), objs.get(f"{parent}:{PLACEHOLDER_SOURCE}"), parent
    )


def _decl_lines(raw: bytes | None) -> set[str]:
    if raw is None:
        return set()
    lines = raw.decode("utf-8", "replace").splitlines()
    return {x.strip() for x in lines if x.strip() and not x.strip().startswith("#")}


def carried_declarations(own: bytes | None, published: list) -> list[str]:
    """Declaration lines the change's own parent carries AND the remote holds at one of its tips."""
    mine = _decl_lines(own)
    if not mine:
        return []
    have: set[str] = set()
    for raw in published:
        have |= _decl_lines(raw)
    return sorted(mine & have)


def _context_from(
    raw: bytes | None,
    ph: bytes | None,
    base: str | None = None,
    extra_paths: list[str] | tuple = (),
    carried: list[str] | tuple = (),
) -> tuple[Allowlist, set[str], list[Finding]]:
    """Build the active declarations from `base`'s allowlist plus carried entries."""
    errs: list[Finding] = []
    allow = Allowlist()
    text = raw.decode("utf-8", "replace") if raw is not None else ""
    if carried:
        text += "\n" + "\n".join(carried) + "\n"
    if raw is not None or carried:
        try:
            if raw is not None:
                raw.decode("utf-8")
            allow = parse_allowlist(text)
        except (UnicodeDecodeError, AllowlistError) as exc:
            errs.append(
                Finding(
                    "ERROR",
                    "allowlist-invalid",
                    ALLOWLIST_PATH,
                    0,
                    "",
                    "",
                    ackable=False,
                    note=str(exc),
                )
            )
    if allow.entries:
        tracked = set(extra_paths)
        if base:
            tracked |= set(
                git("ls-tree", "-r", "--name-only", "-z", base)
                .decode("utf-8", "surrogateescape")
                .split("\0")
            )
        tracked.discard("")
        allow.entries, cap_errs = _capped(allow.entries, tracked)
        errs += cap_errs
    placeholders = placeholder_values(ph.decode("utf-8", "replace")) if ph else set()
    return allow, placeholders, errs


def _capped(entries: list, paths: set[str]) -> tuple[list, list[Finding]]:
    keep, errs, seen = [], [], set()
    for ent in entries:
        kind, pattern = ent[0], ent[1]
        if (kind, pattern, ent[2]) in seen:
            continue
        seen.add((kind, pattern, ent[2]))
        if kind in ("value", "value-re"):
            keep.append(ent)
            continue
        n = sum(1 for t in paths if fnmatch.fnmatchcase(t, pattern))
        if n > MAX_DECL_FILES:
            errs.append(
                Finding(
                    "ERROR",
                    "allowlist-too-broad",
                    ALLOWLIST_PATH,
                    0,
                    f"{kind} {mask(pattern, full=True)}",
                    "",
                    ackable=False,
                    note=f"matches {n} files tracked or changed (more than {MAX_DECL_FILES})",
                )
            )
            continue
        keep.append(ent)
    return keep, errs


def base_within(head: str | None, tips: list[str]) -> str | None:
    """The newest first-parent ancestor of `head` that `tips` reach: what the remote already has on
    this line of history."""
    if not head or not tips:
        return None
    unpublished = set(
        git(
            "rev-list",
            "--stdin",
            input_bytes=("\n".join([head] + [f"^{t}" for t in tips]) + "\n").encode(),
        )
        .decode()
        .split()
    )
    if not unpublished:
        return head
    for c in git("rev-list", "--first-parent", head).decode().split():
        if c not in unpublished:
            return c
    return None


def tracking_tips() -> list[str]:
    """What the local remote-tracking refs say the remotes have: a HINT,
    confirmed with the remote before it may relax anything."""
    out = git("for-each-ref", "--format=%(objectname)", "refs/remotes").decode().split()
    return sorted(set(out))


def declared_context(
    head: str | None, tips: list[str], extra_paths: list[str]
) -> tuple[Allowlist, set[str], list[Finding]]:
    """The declarations `tips` vouch for, as seen from `head`: the published
    base's allowlist, plus the lines `head` carries that a tip already holds."""
    if not head or not tips:
        return Allowlist(), set(), []
    base = base_within(head, tips)
    names = [f"{head}:{ALLOWLIST_PATH}"] + [f"{t}:{ALLOWLIST_PATH}" for t in tips]
    if base:
        names += [f"{base}:{ALLOWLIST_PATH}", f"{base}:{PLACEHOLDER_SOURCE}"]
    objs = read_objects(names)
    carried = carried_declarations(
        objs.get(f"{head}:{ALLOWLIST_PATH}"), [objs.get(f"{t}:{ALLOWLIST_PATH}") for t in tips]
    )
    return _context_from(
        objs.get(f"{base}:{ALLOWLIST_PATH}") if base else None,
        objs.get(f"{base}:{PLACEHOLDER_SOURCE}") if base else None,
        base,
        extra_paths,
        carried,
    )


def env_acks() -> set[str]:
    return {x.strip() for x in re.split(r"[,\s]+", os.environ.get("NORA_PII_ACK", "")) if x.strip()}


def trailer_acks(message: str) -> set[str]:
    """The ids a message's `PII-Ack:` trailers acknowledge. A trailer is a
    human's CLAIM, honoured as one; an `(agent ...)` trailer is not: the
    nothing deterministic stands behind it."""
    out = set()
    for m in re.finditer(rf"(?mi)^{ACK_TRAILER}:[ \t]*([0-9a-f]{{12}})(?:[ \t]+(.*))?$", message):
        if not re.match(r"\(agent\b", (m.group(2) or "").strip()):
            out.add(m.group(1))
    return out


def replay_acks() -> set[str]:
    """During `git rebase` or `git cherry-pick`, the acknowledgements recorded in the commit being
    replayed (REBASE_HEAD / CHERRY_PICK_HEAD): its finding was decided when it was first
    committed, and the trailer travels with the message."""
    out: set[str] = set()
    for name in ("REBASE_HEAD", "CHERRY_PICK_HEAD"):
        sha = rev_exists(name)
        if sha:
            out |= trailer_acks(git("log", "-1", "--format=%B", sha).decode("utf-8", "replace"))
    return out
