"""Execution modes: staged, message, push, commits, tree, and declare-coords."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys

from pii import git_ops as _git_ops
from pii import normalise as _normalise
from pii import shapes as _shapes
from pii.git_ops import (
    BlobJob,
    GitError,
    Report,
    _context_from,
    carried_declarations,
    declared_context,
    env_acks,
    judge_blob,
    parse_raw_z,
    read_objects,
    replay_acks,
    tracking_tips,
    trailer_acks,
)
from pii.lists import Allowlist, Denylist, normalise_key
from pii.normalise import (
    ALLOWLIST_PATH,
    EMPTY_TREE,
    ERROR,
    PASS,
    PLACEHOLDER_SOURCE,
    ConfigError,
    Finding,
    _decode,
    finding_id,
    mask,
    normalise_line,
    normalise_text,
)
from pii.report import _gitdir, apply_acks
from pii.scanner import Scanner
from pii.shapes import EMAIL_RX, placeholder_email, scan_coords

# --------------------------------------------------------------------------
# Modes


def _outcome(rep: Report) -> set:
    return {(f.status, f.rule, f.path, f.line, f.key) for f in rep.findings}


def mode_staged(deny: Denylist) -> Report:
    """The index, judged with the declarations the remote vouches for
    (with_confirmed_declarations)."""
    head = _git_ops.rev_exists("HEAD")
    changed = (
        _git_ops.git("diff-index", "--cached", "--name-only", "-z", head or EMPTY_TREE)
        .decode("utf-8", "surrogateescape")
        .split("\0")
    )
    return with_confirmed_declarations(
        head, [c for c in changed if c], lambda ctx: _mode_staged(deny, ctx, head)
    )


def _current_branch() -> str:
    """Return the branch being committed to, handling detached HEAD states."""
    branch = _git_ops.git("rev-parse", "--abbrev-ref", "HEAD", check=False).decode().strip()
    if branch and branch != "HEAD":
        return branch
    gitdir = _gitdir()
    for d in ("rebase-merge", "rebase-apply"):
        try:
            with open(os.path.join(gitdir, d, "head-name"), encoding="utf-8") as fh:
                return fh.read().strip().removeprefix("refs/heads/")
        except OSError:
            continue
    return ""


def _upstream_remote() -> str | None:
    """The URL of the remote the current branch tracks, else `origin`."""
    branch = _current_branch()
    name = (
        _git_ops.git("config", "--get", f"branch.{branch}.remote", check=False).decode().strip()
        if branch
        else ""
    ) or "origin"
    url = _git_ops.git("remote", "get-url", name, check=False).decode().strip()
    return url or None


def _mode_staged(deny: Denylist, ctx: tuple, head: str | None) -> Report:
    merge_heads = []
    gitdir = _git_ops.git("rev-parse", "--git-dir").decode().strip()
    mh = os.path.join(gitdir, "MERGE_HEAD")
    if os.path.exists(mh):
        with open(mh) as fh:
            merge_heads = [x.strip() for x in fh.read().split() if x.strip()]
    allow, placeholders, errs = ctx
    rep = Report(findings=list(errs))
    raw = _git_ops.git(
        "diff-index", "--cached", "-z", "-M", "--raw", "--no-abbrev", head or EMPTY_TREE
    )
    entries = parse_raw_z(raw)
    names: list[str] = []
    jobs_meta = []
    for _om, nm, osha, nsha, status, _src, dst in entries:
        if status.startswith("D") or nm == "000000":
            continue
        if dst == ALLOWLIST_PATH:
            rep.notices.append(
                f"pii: {ALLOWLIST_PATH} changed; declarations take effect once this commit is "
                "PUSHED, never in it (push it on its own, then commit what it covers)"
            )
        olds = [osha if not set(osha) <= {"0"} else None]
        olds += [f"{m}:{dst}" for m in merge_heads]
        if nm != "160000":
            names.append(nsha)
        names += [o for o in olds if o]
        jobs_meta.append((dst, nm, nsha, olds, status[0] in "ARC"))
    objs = read_objects(names)
    sc = Scanner(deny, allow, placeholders)
    acks = env_acks() | replay_acks()
    for dst, nm, nsha, olds, new_path in jobs_meta:
        job = BlobJob(
            dst,
            nm,
            objs.get(nsha) if nm != "160000" else None,
            [objs.get(o) if o else None for o in olds],
            new_path,
        )
        rep.extend(judge_blob(job, sc, allow, acks))
    return rep


def _ident_findings(sc: Scanner, label: str, ident: str) -> list[Finding]:
    out = []
    for _s, _e, kind, key in sc.denylist_hits(normalise_line(ident)):
        out.append(
            Finding(
                "FAIL",
                f"denylist:{kind}",
                label,
                0,
                mask(key, full=True),
                finding_id(label, ident),
                ackable=False,
            )
        )
    for m in EMAIL_RX.finditer(ident):
        if not placeholder_email(m.group()) and not sc.cleared(normalise_key(m.group())):
            out.append(
                Finding("FAIL", "email", label, 0, mask(m.group()), finding_id(label, ident))
            )
    return out


def message_findings(sc: Scanner, body: str, label: str = "<commit-message>") -> list[Finding]:
    if not body.strip():
        return []
    scan = sc.scan_text(body, label)
    out = list(scan.findings)
    if scan.coords is not None and scan.coords.over:
        out.append(
            Finding(
                "FAIL",
                "coords",
                "<commit-message>",
                scan.coords.points[0][0],
                f"rows={scan.coords.rows} clusters={scan.coords.clusters}",
                finding_id("<commit-message>", f"<coords {scan.coords.digest()}>"),
            )
        )
    return out


def mode_message(deny: Denylist, msg_path: str) -> Report:
    """The message and the identity, with the declarations the remote
    vouches for -- the same confirmation pre-commit uses."""
    head = _git_ops.rev_exists("HEAD")
    if not head:
        return _mode_message(deny, msg_path, (Allowlist(), set(), []))
    return with_confirmed_declarations(head, [], lambda ctx: _mode_message(deny, msg_path, ctx))


def _mode_message(deny: Denylist, msg_path: str, ctx: tuple) -> Report:
    allow, placeholders, errs = ctx
    rep = Report(findings=list(errs), scanned=1)
    # The WHOLE file: `git commit -m` and --cleanup=verbatim keep `#` lines and text past the
    # scissors, so stripping them first skipped text that lands in the commit. Over-strict on git's
    # own comment template is the price.
    with open(msg_path, encoding="utf-8", errors="surrogateescape") as fh:
        body = fh.read()
    sc = Scanner(deny, allow, placeholders)
    rep.findings += message_findings(sc, body)
    for label, var in (("<author>", "GIT_AUTHOR_IDENT"), ("<committer>", "GIT_COMMITTER_IDENT")):
        ident = _git_ops.git("var", var, check=False).decode("utf-8", "replace").strip()
        ident = re.sub(r"\s+\d+\s+[+-]\d{4}$", "", ident)
        rep.findings += _ident_findings(sc, label, ident)
    return rep


def _batch_diffs(pairs: list[tuple[str, str]]) -> list[list[tuple]]:
    """Run one batched `git diff-tree --stdin` across all (parent, commit) pairs."""
    out: list[list[tuple]] = []
    for parent, commit in pairs:
        if parent == EMPTY_TREE:
            out.append(
                parse_raw_z(
                    _git_ops.git(
                        "diff-tree", "-r", "-z", "--raw", "-M", "--no-abbrev", EMPTY_TREE, commit
                    )
                )
            )
        else:
            out.append([])  # filled below
    real = [(i, pc) for i, pc in enumerate(pairs) if pc[0] != EMPTY_TREE]
    if not real:
        return out
    raw = _git_ops.git(
        "diff-tree",
        "--stdin",
        "--always",
        "-r",
        "-z",
        "--raw",
        "-M",
        "--no-abbrev",
        input_bytes="".join(f"{c} {p}\n" for _, (p, c) in real).encode(),
    )
    toks = raw.split(b"\0")
    i = 0
    for slot, _pair in real:
        while i < len(toks) and not toks[i]:
            i += 1
        i += 1  # the header
        entries = []
        while i < len(toks) and toks[i].startswith(b":"):
            om, nm, osha, nsha, status = toks[i][1:].decode().split(" ")
            src = toks[i + 1].decode("utf-8", "surrogateescape")
            if status[0] in "RC":
                dst = toks[i + 2].decode("utf-8", "surrogateescape")
                i += 3
            else:
                dst = src
                i += 2
            entries.append((om, nm, osha, nsha, status, src, dst))
        out[slot] = entries
    return out


def _changes_from(per_parent_entries: list[list[tuple]]) -> list[tuple[str, str, str, list]]:
    """Return (dst, new_mode, new_sha, olds-per-parent) for every changed path."""
    per_parent = [{e[6]: e for e in entries} for entries in per_parent_entries]
    paths = set()
    for d in per_parent:
        paths |= {k for k, e in d.items() if not e[4].startswith("D") and e[1] != "000000"}
    if len(per_parent) > 1:
        paths = {p for p in paths if all(p in d for d in per_parent)}
    out = []
    for p in sorted(paths):
        es = [d[p] for d in per_parent]
        olds = [e[2] if not set(e[2]) <= {"0"} else None for e in es]
        new_path = all(e[4][0] in "ARC" for e in es)
        out.append((p, es[0][1], es[0][3], olds, new_path))
    return out


def remote_has(remote: str) -> set[str]:
    """Every object id the TARGET remote advertises that exists here too."""
    raw = ls_remote(remote)
    ids = {ln.split("\t", 1)[0] for ln in raw.splitlines() if "\t" in ln}
    if not ids:
        return set()
    probe = _git_ops.git(
        "cat-file", "--batch-check", input_bytes=("\n".join(sorted(ids)) + "\n").encode()
    )
    return {
        ln.split(" ", 1)[0] for ln in probe.decode().splitlines() if not ln.endswith(" missing")
    }


LS_REMOTE_TIMEOUT = 20.0


def ls_remote(remote: str) -> str:
    """`git ls-remote`, never interactive and never unbounded: no terminal or GUI credential prompt,
    ssh in batch mode, and a timeout."""
    env = dict(os.environ)
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_ASKPASS="/usr/bin/false",
        SSH_ASKPASS="/usr/bin/false",
        GIT_SSH_COMMAND=env.get("GIT_SSH_COMMAND", "ssh")
        + " -o BatchMode=yes -o ConnectTimeout=10",
    )
    try:
        p = subprocess.run(  # noqa: S603 - fixed argv
            ["git", "ls-remote", remote],  # noqa: S607
            capture_output=True,
            env=env,
            stdin=subprocess.DEVNULL,
            timeout=LS_REMOTE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git ls-remote timed out after {LS_REMOTE_TIMEOUT:.0f}s") from exc
    if p.returncode != 0:
        raise GitError(f"git ls-remote: {p.stderr.decode(errors='replace').strip()[:300]}")
    return p.stdout.decode()


BASELINE_HEADER = "# nora-pii-baseline v2"


def baseline(rep: Report, remote_url: str) -> set[str]:
    """Cutover: pushing to a NEW remote -- the scrubbed public repository -- makes every commit
    "new", and the residue in the history can never pass."""
    path = os.environ.get("NORA_PII_PUSH_BASELINE", "").strip()
    if not path:
        return set()
    pinned = os.environ.get("NORA_PII_PUSH_BASELINE_SHA256", "").strip().lower()
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise ConfigError(f"NORA_PII_PUSH_BASELINE={path!r}: {exc}") from exc
    digest = hashlib.sha256(raw).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", pinned):
        raise ConfigError(
            "NORA_PII_PUSH_BASELINE needs NORA_PII_PUSH_BASELINE_SHA256=<the manifest's full "
            "sha256>, pinned where the manifest was verified: unpinned, any file is a manifest"
        )
    if digest != pinned:
        raise ConfigError(
            f"NORA_PII_PUSH_BASELINE={path!r}: sha256 {digest[:16]}... is not the pinned "
            "NORA_PII_PUSH_BASELINE_SHA256: the manifest changed since it was verified"
        )
    try:
        lines = [x.strip() for x in raw.decode("utf-8").splitlines() if x.strip()]
    except UnicodeDecodeError as exc:
        raise ConfigError(f"NORA_PII_PUSH_BASELINE={path!r}: not UTF-8") from exc
    if not lines or lines[0] != BASELINE_HEADER:
        raise ConfigError(
            f"NORA_PII_PUSH_BASELINE={path!r}: not a `{BASELINE_HEADER}` manifest (v1 manifests "
            "were not bound to a remote and are refused)"
        )
    body = [x for x in lines[1:] if not x.startswith("#")]
    remotes = [x.split(None, 1)[1].strip() for x in body if x.startswith("remote ")]
    ids = [x for x in body if not x.startswith("remote ")]
    if len(remotes) != 1:
        raise ConfigError(f"NORA_PII_PUSH_BASELINE={path!r}: needs exactly one `remote <url>` line")
    if remotes[0] != remote_url:
        raise ConfigError(
            f"NORA_PII_PUSH_BASELINE={path!r}: names a different remote than this push's; a "
            "manifest counts only for the remote it was verified for"
        )
    if not all(re.fullmatch(r"[0-9a-f]{40}", x) for x in ids):
        raise ConfigError(f"NORA_PII_PUSH_BASELINE={path!r}: every line must be a full commit id")
    if ids:
        probe = _git_ops.git(
            "cat-file", "--batch-check", input_bytes=("\n".join(ids) + "\n").encode()
        )
        ids = [
            ln.split()[0]
            for ln in probe.decode().splitlines()
            if len(ln.split()) == 3 and ln.split()[1] == "commit"
        ]
    rep.notices.append(
        f"pii: CUTOVER BASELINE in use: exactly {len(ids)} listed commit(s) from {path} "
        f"(sha256 {digest[:16]}) count as already published to this remote; everything else, "
        "their ancestors included, is scanned"
    )
    return set(ids)


def ref_findings(sc: Scanner, ref: str) -> tuple[list[Finding], str]:
    """A ref name is published with the push: it goes through the denylist like a path, and is shown
    masked when it matched (a tag named after a person must not be printed as written)."""
    scan = sc.scan_text(ref.replace("/", " / "), "<ref>", shapes=False, coords=False)
    if not scan.findings:
        return [], ref
    shown = f"<ref {hashlib.sha256(ref.encode('utf-8', 'surrogateescape')).hexdigest()[:10]}>"
    for f in scan.findings:
        f.path, f.line, f.text = shown, 0, ref
        f.note = "in a ref name"
        f.fid = finding_id(shown, ref, f.rule, f.key)
    return scan.findings, shown


def _tag_chain(sha: str) -> tuple[list[tuple[str, str, str]], str, str]:
    """Peel an annotated tag into (tag chain, target sha, target object type)."""
    tags = []
    typ = _git_ops.git("cat-file", "-t", sha).decode().strip()
    while typ == "tag":
        raw = _git_ops.git("cat-file", "tag", sha).decode("utf-8", "surrogateescape")
        head, _, message = raw.partition("\n\n")
        fields = dict(ln.split(" ", 1) for ln in head.splitlines() if " " in ln)
        tagger = re.sub(r"\s+\d+\s+[+-]\d{4}$", "", fields.get("tagger", ""))
        tags.append((sha, tagger, message))
        sha, typ = fields["object"], fields["type"]
    return tags, sha, typ


def _scan_pushed_non_commit(
    shown: str,
    target: str,
    typ: str,
    exclude: set[str],
    sc: Scanner,
    rep: Report,
) -> None:
    """Scan every blob reachable from a pushed tag targeting a bare blob or tree."""
    listing = _git_ops.git(
        "rev-list",
        "--objects",
        "--stdin",
        input_bytes=("\n".join([target] + [f"^{x}" for x in sorted(exclude)]) + "\n").encode(),
    ).decode()
    objs = [ln.split(" ", 1) for ln in listing.splitlines()]
    if typ == "blob":
        objs = [[target, "<blob>"]]
    blobs = read_objects([o[0] for o in objs])
    for o in objs:
        data = blobs.get(o[0])
        if data is None or _git_ops.git("cat-file", "-t", o[0]).decode().strip() != "blob":
            continue
        path = o[1] if len(o) > 1 else "<blob>"
        sub = judge_blob(BlobJob(path, "100644", data, [None], True), sc, Allowlist(), set())
        for f in sub.findings:
            f.path = f"{shown} {f.path}"
        rep.extend(sub)


def _collect_pushed_commits(
    shown: str,
    target: str,
    exclude: set[str],
    clean: set[str],
    rep: Report,
) -> list[str]:
    """List new commits reachable from `target`, enforcing `PUSH_MAX`."""
    limit = [] if clean else [f"--max-count={_normalise.PUSH_MAX + 1}"]
    found = (
        _git_ops.git(
            "rev-list",
            *limit,
            "--stdin",
            input_bytes=("\n".join([target] + [f"^{x}" for x in sorted(exclude)]) + "\n").encode(),
        )
        .decode()
        .split()
    )
    found = [x for x in found if x not in clean]
    if len(found) > _normalise.PUSH_MAX:
        rep.findings.append(
            Finding(
                "ERROR",
                "push-too-long",
                shown,
                0,
                f">{_normalise.PUSH_MAX} commits the remote does not have",
                "",
                ackable=False,
                note="raise NORA_PII_PUSH_MAX to look at all of them",
            )
        )
        found = found[: _normalise.PUSH_MAX]
    return found


def mode_push(deny: Denylist, stdin_lines: list[str], remote: str | None) -> Report:
    rep = Report()
    zero = "0" * 40
    if not remote:
        rep.findings.append(
            Finding(
                "ERROR",
                "push-remote",
                "<push>",
                0,
                "",
                "",
                ackable=False,
                note="the pre-push hook passes the remote; run from it",
            )
        )
        return rep
    _shapes._PUSH_DECODED[0] = 0
    try:
        published = remote_has(remote)
        clean = baseline(rep, remote)
    except ConfigError as exc:
        rep.findings.append(
            Finding("ERROR", "config", "<env>", 0, "", "", ackable=False, note=str(exc))
        )
        return rep
    except GitError as exc:
        rep.findings.append(
            Finding(
                "ERROR",
                "remote-unreachable",
                remote,
                0,
                "",
                "",
                ackable=False,
                note=f"could not ask the remote what it already has: {exc}",
            )
        )
        return rep
    shas: list[str] = []
    seen: set[str] = set()
    sc = Scanner(deny, Allowlist(), set())
    for line in stdin_lines:
        parts = line.split()
        if len(parts) < 4 or parts[1] == zero:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts[:4]
        if local_sha == remote_sha:
            continue
        shown = local_ref
        for ref in dict.fromkeys((local_ref, remote_ref)):
            fs, disp = ref_findings(sc, ref)
            rep.findings += fs
            if ref == local_ref:
                shown = disp
        # Only advertised remote tips exclude history; baseline commits are filtered individually.
        exclude = set(published)
        if remote_sha != zero and remote_sha in published:
            exclude.add(remote_sha)
        tags, target, typ = _tag_chain(local_sha)
        for tsha, tagger, message in tags:
            fs = message_findings(sc, message) + _ident_findings(sc, "<tagger>", tagger)
            for f in fs:
                f.path = f"{shown} ({tsha[:10]}) {f.path}"
            rep.findings += fs
            rep.scanned += 1
        if typ in ("blob", "tree"):
            _scan_pushed_non_commit(shown, target, typ, exclude, sc, rep)
            continue
        if typ != "commit":
            continue
        for x in _collect_pushed_commits(shown, target, exclude, clean, rep):
            if x not in seen:
                seen.add(x)
                shas.append(x)
    return scan_commits(deny, shas, rep, sorted(published))


def scan_commits(
    deny: Denylist, shas: list[str], rep: Report | None = None, tips: list[str] | tuple = ()
) -> Report:
    """Every commit in `shas`. `tips`: what the target remote advertises
    (pre-push), whose allowlists vouch for declarations a rebase rewrote."""
    rep = rep or Report()
    if not shas:
        return rep
    fmt = "%H%x00%P%x00%an <%ae>%x00%cn <%ce>%x00%B%x00%x01"
    raw = _git_ops.git("log", "--no-walk=unsorted", f"--format={fmt}", *shas).decode(
        "utf-8", "surrogateescape"
    )
    meta = {}
    for rec in raw.split("\x01"):
        rec = rec.lstrip("\n")
        if not rec:
            continue
        sha, parents, author, committer, body, _ = rec.split("\x00")
        meta[sha] = (parents.split(), author, committer, body)
    # Every diff in one diff-tree, every object and every parent's
    # declarations in one cat-file: a 200-commit push is two processes, not
    # four hundred.
    pairs, owner = [], []
    for sha in shas:
        for p in meta[sha][0] or [EMPTY_TREE]:
            pairs.append((p, sha))
            owner.append(sha)
    diffs = _batch_diffs(pairs)
    by_commit: dict[str, list] = {}
    for sha, entries in zip(owner, diffs, strict=True):
        by_commit.setdefault(sha, []).append(entries)
    changes = {sha: _changes_from(by_commit[sha]) for sha in shas}
    # Declarations come from the newest first-parent ancestor OUTSIDE the
    # range (what the remote already has), not from each commit's parent: a
    # declaration pushed in the same range as its payload exempts nothing.
    in_range = set(shas)

    def base_of(sha: str) -> str:
        c = sha
        while c in in_range:
            ps = meta[c][0]
            if not ps:
                return ""
            c = ps[0]
        return c

    bases = {sha: base_of(sha) for sha in shas}
    firsts = sorted({b for b in bases.values() if b})
    owns = sorted({meta[sha][0][0] for sha in shas if meta[sha][0]})
    names = [c[2] for sha in shas for c in changes[sha] if c[1] != "160000"]
    names += [o for sha in shas for c in changes[sha] for o in c[3] if o]
    names += [f"{p}:{x}" for p in firsts for x in (ALLOWLIST_PATH, PLACEHOLDER_SOURCE)]
    names += [f"{p}:{ALLOWLIST_PATH}" for p in owns + list(tips)]
    names += list(shas)  # the raw commit objects, for their headers
    objs = read_objects(names)
    published = [objs.get(f"{t}:{ALLOWLIST_PATH}") for t in tips]
    # the cap counts what the range touches too, not only what the base tracks
    touched = sorted({c[0] for sha in shas for c in changes[sha]})
    ctx_cache: dict[tuple, tuple] = {}

    def context(sha: str) -> tuple:
        base = bases[sha]
        own = objs.get(f"{meta[sha][0][0]}:{ALLOWLIST_PATH}") if meta[sha][0] else None
        carried = tuple(carried_declarations(own, published)) if tips else ()
        key = (base, carried)
        if key not in ctx_cache:
            if not base and not carried:
                ctx_cache[key] = (Allowlist(), set(), [])
            else:
                ctx_cache[key] = _context_from(
                    objs.get(f"{base}:{ALLOWLIST_PATH}") if base else None,
                    objs.get(f"{base}:{PLACEHOLDER_SOURCE}") if base else None,
                    base or None,
                    touched,
                    carried,
                )
        return ctx_cache[key]

    for sha in shas:
        parents, author, committer, body = meta[sha]
        allow, placeholders, errs = context(sha)
        sc = Scanner(deny, allow, placeholders)
        raw_commit = (objs.get(sha) or b"").decode("utf-8", "surrogateescape")
        acks = trailer_acks(body)
        sub = Report(findings=list(errs))
        for dst, nm, nsha, olds, new_path in changes[sha]:
            job = BlobJob(
                dst,
                nm,
                objs.get(nsha) if nm != "160000" else None,
                [objs.get(o) if o else None for o in olds],
                new_path,
            )
            sub.extend(judge_blob(job, sc, allow, acks))
        sub.findings += message_findings(sc, body)
        sub.findings += message_findings(sc, extra_headers(raw_commit), "<commit-header>")
        sub.findings += _ident_findings(sc, "<author>", author) + _ident_findings(
            sc, "<committer>", committer
        )
        for f in sub.findings:
            f.path = f"{sha[:10]} {f.path}"
        apply_acks(sub.findings, acks)
        rep.extend(sub)
    return rep


def extra_headers(raw_commit: str) -> str:
    """The commit object's headers other than tree, parent, author, committer
    and signatures (so an `x-owner` header is read). A mergetag's embedded
    tag -- message included -- is kept."""
    head, _, _msg = raw_commit.partition("\n\n")
    out, skip = [], False
    for line in head.split("\n"):
        if line.startswith(" "):
            if not skip:
                out.append(line[1:])
            continue
        key = line.split(" ", 1)[0]
        skip = key in ("tree", "parent", "author", "committer", "gpgsig", "gpgsig-sha256")
        if not skip:
            out.append(line)
    return "\n".join(x for x in out if not x.startswith(("-----BEGIN", "-----END")))


def mode_tree(deny: Denylist, rev: str, allow_from_worktree: bool) -> Report:
    commit = _git_ops.rev_exists(rev)
    if not commit:
        raise GitError(f"no such revision: {rev}")
    if allow_from_worktree:
        # the same parse and the same caps as a published allowlist, including
        # the file-count cap
        top = _git_ops.git("rev-parse", "--show-toplevel").decode().strip()

        def read(rel: str) -> bytes | None:
            try:
                with open(os.path.join(top, rel), "rb") as fh:
                    return fh.read()
            except FileNotFoundError:
                return None

        allow, placeholders, errs = _context_from(
            read(ALLOWLIST_PATH), read(PLACEHOLDER_SOURCE), commit
        )
    else:
        allow, placeholders, errs = _git_ops.load_context(commit)
    rep = Report(findings=errs)
    listing = _git_ops.git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")
    items = []
    for ent in listing:
        if not ent:
            continue
        meta, path = ent.split(b"\t", 1)
        mode, _typ, sha = meta.decode().split(" ")
        items.append((path.decode("utf-8", "surrogateescape"), mode, sha))
    objs = read_objects([s for _, m, s in items if m != "160000"])
    sc = Scanner(deny, allow, placeholders)
    for path, mode, sha in items:
        job = BlobJob(path, mode, objs.get(sha) if mode != "160000" else None, [None])
        rep.extend(judge_blob(job, sc, allow, set()))
    return rep


def mode_declare_coords(path: str) -> int:
    staged = read_objects([f":{path}"]).get(f":{path}")
    if staged is not None:
        data = staged
    else:
        with open(path, "rb") as fh:
            data = fh.read()
    text, _ = _decode(data)
    if text is None:
        print(f"pii: {path} is not text", file=sys.stderr)
        return ERROR
    res = scan_coords(normalise_text(text).split("\n"))
    print(f"coords {path} sha256={res.digest()} -- <reason: why this table is generated / safe>")
    print(
        f"# rows={res.rows} clusters={res.clusters} max-in-one-place={res.max_rows} "
        f"score={res.score}",
        file=sys.stderr,
    )
    return PASS


def with_confirmed_declarations(head: str | None, extra_paths: list[str], scan) -> Report:
    """`scan(ctx)` with the declarations the remote vouches for."""
    strict = scan((Allowlist(), set(), []))
    local = declared_context(head, tracking_tips(), extra_paths)
    declared = scan(local)
    if _outcome(strict) == _outcome(declared):
        return declared
    remote = _upstream_remote()
    try:
        tips = sorted(remote_has(remote)) if remote else None
    except GitError:
        tips = None
    if tips is None:
        strict.notices.append(
            "pii: declarations NOT honoured: could not ask the remote what it has (offline, or "
            "no remote); the strict result stands"
        )
        return strict
    confirmed = scan(declared_context(head, tips, extra_paths))
    if _outcome(confirmed) != _outcome(declared):
        confirmed.notices.append(
            "pii: declarations NOT honoured where only local refs vouch for them: the remote "
            "does not have them (a forged or stale ref; `git fetch` if the remote moved)"
        )
    return confirmed
