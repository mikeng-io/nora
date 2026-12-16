"""Check changed comments and docstrings against the engineering standard."""

from __future__ import annotations

import argparse
import ast
import html
import io
import os
import re
import sys
import tokenize
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from scripts.comment_lexer import go_comments, js_comments, line_end
from scripts.comment_tools import Function, ToolDocstrings
from scripts.git_changes import BlobReader, changed_files, git
from scripts.log_markers import LOG_MARKER

LANGUAGES = {
    ".py": "Python",
    ".go": "Go",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".toml": "TOML",
}
LIMITS = {"comment block": 3, "private function": 1, "public function": 3, "class": 3, "module": 5}
CONTENT_RULES = {
    "log marker": LOG_MARKER,
    "history": re.compile(
        r"\b(?:used to be|(?:i|we|you|it|he|she|they) used to|formerly|"
        r"previously (?:was|were|had|did)|"
        r"was (?:renamed|moved|removed))\b",
        re.I,
    ),
    "review or incident": re.compile(
        r"\b(?:the reviewer found|found in review|"
        r"(?:the|reported an?|caused an?) (?:regression|incident))\b"
        r"(?![-_]| (?:analysis|coefficient|id|identifier|key|number|table|type|model))",
        re.I,
    ),
    "measurement narrative": re.compile(
        r"\b(?:we saw|benchmarked|(?:we|I) measured)\b"
        r"|^measured\s+\d",
        re.I,
    ),
    "named test": re.compile(r"(?:\btests/[\w./-]+\.py\b|::test_\w+\b)"),
    "work item": re.compile(r"(?<![\w-])(?:TODO|FIXME|XXX|HACK)(?![\w-])"),
}
_STRING_START = re.compile(r"(?i)[ru]*('''|\"\"\"|['\"])")
_TOML = re.compile(
    r'"{3}(?:\\[\s\S]|"(?!"{2})|[^"\\])*"{3,5}'
    r"|'{3}[\s\S]*?'{3,5}"
    r"""|"(?:\\.|[^"\\\n])*"|'[^'\n]*'|(?P<line>\#[^\n]*)"""
)


@dataclass(frozen=True)
class Line:
    number: int
    raw: str
    text: str


@dataclass(frozen=True)
class Violation:
    line: int
    category: str
    message: str
    text: tuple[str, ...]


@dataclass
class Source:
    lines: list[str]
    comments: dict[int, Line]
    blocks: list[list[Line]]
    docstrings: list[tuple[str, list[Line]]]

    def violations(self) -> Iterator[Violation]:
        for kind, lines in [("comment block", block) for block in self.blocks] + self.docstrings:
            limit = LIMITS.get(kind)
            length = sum(bool(line.text.strip()) for line in lines)
            if limit is not None and length > limit:
                text = tuple(line.raw.lstrip() for line in lines)
                message = f"{kind} has {length} lines (limit {limit})"
                yield Violation(lines[0].number, "length", message, text)
        prose = [*self.comments.values(), *(line for _, doc in self.docstrings for line in doc)]
        for line in prose:
            for rule, pattern in CONTENT_RULES.items():
                if pattern.search(line.raw if rule == "log marker" else line.text.lstrip()):
                    yield Violation(line.number, rule, rule, (line.raw.lstrip(),))

    def additions(self, before: list[str]) -> Counter[str]:
        docs = {line.number for _, doc in self.docstrings for line in doc}
        comments = {line.number for block in self.blocks for line in block}
        counts: Counter[str] = Counter()
        for tag, _, _, start, end in SequenceMatcher(None, before, self.lines).get_opcodes():
            if tag in {"insert", "replace"}:
                for index in range(start, end):
                    if self.lines[index].strip():
                        row = index + 1
                        kind = (
                            "docstring" if row in docs else "comment" if row in comments else "code"
                        )
                        counts[kind] += 1
        return counts


def _groups(lines: dict[int, Line]) -> list[list[Line]]:
    groups: list[list[Line]] = []
    for row, line in sorted(lines.items()):
        if groups and groups[-1][-1].number + 1 == row:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def _doc_lines(token: tokenize.TokenInfo) -> Iterator[Line]:
    prefix = _STRING_START.match(token.string)
    if prefix is None:
        raise ValueError("unrecognized docstring delimiter")
    text = token.string[prefix.end() : -len(prefix[1])].split("\n")
    for index, raw in enumerate(token.string.split("\n")):
        yield Line(token.start[0] + index, raw, text[index])


def _doc_kind(node: ast.Module | ast.ClassDef | Function) -> str:
    if isinstance(node, ast.Module):
        return "module"
    if isinstance(node, ast.ClassDef):
        return "class"
    dunder = node.name.startswith("__") and node.name.endswith("__")
    private = node.name.startswith("_") and not dunder
    return "private function" if private else "public function"


def _python(path: str, text: str, tools: Callable[[], set[int]], *, report_only: bool) -> Source:
    tree = ast.parse(text, filename=path)
    lines = text.split("\n")
    comments = {}
    full = {}
    strings: dict[int, list[tokenize.TokenInfo]] = defaultdict(list)
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        row, column = tok.start
        if tok.type == tokenize.COMMENT:
            if row == 1 and tok.string.startswith("#!"):
                continue
            line = Line(row, tok.string, tok.string[1:])
            comments[row] = line
            if not lines[row - 1][:column].strip():
                full[row] = line
        if tok.type == tokenize.STRING:
            strings[row].append(tok)

    docs = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node, clean=False) is None:
            continue
        value = node.body[0].value
        pieces: dict[int, Line] = {}
        for row in range(value.lineno, value.end_lineno + 1):
            for token in strings.get(row, ()):
                column = len(lines[row - 1][: token.start[1]].encode())
                if row == value.lineno and column < value.col_offset:
                    continue
                if row == value.end_lineno and column >= value.end_col_offset:
                    continue
                for line in _doc_lines(token):
                    if prior := pieces.get(line.number):
                        line = Line(line.number, prior.raw + line.raw, prior.text + line.text)
                    pieces[line.number] = line
        doc = list(pieces.values())
        kind = _doc_kind(node)
        if (
            not report_only
            and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and sum(bool(line.text.strip()) for line in doc) > LIMITS[kind]
            and node.lineno in tools()
        ):
            kind = "tool"
        docs.append((kind, doc))
    return Source(lines, comments, _groups(full), docs)


def _other(text: str, language: str) -> Source:
    if language == "TOML":
        tomllib.loads(text)
        spans = ((tok.start(), tok.end(), True) for tok in _TOML.finditer(text) if tok.lastgroup)
    else:
        spans = go_comments(text) if language == "Go" else js_comments(text)
    comments: dict[int, Line] = {}
    row, last, occupied = 1, 0, False
    for start, end, closed in spans:
        row += text.count("\n", last, start)
        if (newline := text.rfind("\n", last, start)) >= 0:
            last, occupied = newline + 1, False
        if not closed:
            raise ValueError(f"line {row}: unterminated block comment")
        raw = text[start:end]
        if (
            not occupied
            and not text[last:start].strip()
            and not text[end : line_end(text, end)].strip()
        ):
            for offset, part in enumerate(raw.split("\n")):
                prose = part.lstrip().removeprefix("//").removeprefix("#")
                prose = prose.removeprefix("/*").removesuffix("*/").lstrip().removeprefix("*")
                comments[row + offset] = Line(row + offset, part, prose)
        row += raw.count("\n")
        last, occupied = end, True
    return Source(text.split("\n"), comments, _groups(comments), [])


class Snapshot:
    def __init__(self, root: Path, revision: str | None, blobs: BlobReader):
        self.revision = revision
        self.blobs = blobs
        self.tools = ToolDocstrings(root, revision, blobs)

    def text(self, path: str, *, optional: bool = False) -> str | None:
        try:
            data = (
                self.blobs.get(self.revision, path)
                if optional
                else self.blobs.read(self.revision, path)
            )
            if data is None:
                return None
            if _language(path) == "Python":
                encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
                return io.TextIOWrapper(io.BytesIO(data), encoding=encoding).read()
            return data.decode("utf-8").replace("\r\n", "\n")
        except (SyntaxError, ValueError, OSError) as exc:
            raise ValueError(f"{path} ({self.revision or 'index'}): {exc}") from exc

    def source(self, path: str, text: str, *, report_only: bool = False) -> Source:
        language = _language(path)
        try:
            if language == "Python":
                return _python(
                    path, text, lambda: self.tools.lines.get(path, set()), report_only=report_only
                )
            return _other(text, language)
        except (SyntaxError, ValueError, OSError, tokenize.TokenError) as exc:
            raise ValueError(f"{path} ({self.revision or 'index'}): {exc}") from exc

    def violations(self, path: str, text: str) -> Counter[Key]:
        return Counter(map(_identity, self.source(path, text).violations()))


Key = tuple[str, tuple[str, ...]]


def _language(path: str | None) -> str:
    return LANGUAGES.get(Path(path).suffix, "") if path else ""


def _identity(hit: Violation) -> Key:
    return hit.category, hit.text


def _anchor(key: Key) -> str:
    # Each word lies within a source token, including when Python joins literals.
    return max((word for line in key[1] for word in re.findall(r"\w+", line)), key=len, default="")


def _resolve_ref(root: Path, ref: str) -> str:
    return (
        git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    )


def _remaining(
    hits: list[tuple[str, Violation]], carried: Counter[Key]
) -> Iterator[tuple[str, Violation]]:
    for path, hit in hits:
        if path.startswith("nora/") and not path.startswith("nora/infra/sql/migrations/"):
            yield path, hit
            continue
        key = _identity(hit)
        if carried[key]:
            carried[key] -= 1
        else:
            yield path, hit


def _merge_remaining(
    hits: list[tuple[str, Violation]], other: Snapshot, base_hits: dict[str, Counter[Key]]
) -> Iterator[tuple[str, Violation]]:
    by_path: dict[str, list[tuple[str, Violation]]] = defaultdict(list)
    for path, hit in hits:
        by_path[path].append((path, hit))
    for path, items in by_path.items():
        carries: Counter[Key] = Counter()
        text = other.text(path, optional=True)
        if text is not None and any(_anchor(_identity(hit)) in text for _, hit in items):
            carries = other.violations(path, text) - base_hits.get(path, Counter())
        yield from _remaining(items, carries)


def _scan(
    root: Path, base: str | None, blobs: BlobReader, *, report: bool, report_only: bool
) -> list[tuple[str, Violation]]:
    old = Snapshot(root, base or "HEAD", blobs)
    new = Snapshot(root, "HEAD" if base else None, blobs)
    base_hits: dict[str, Counter[Key]] = {}
    deferred_base: list[str] = []
    carried: Counter[Key] = Counter()
    pending: list[tuple[str, Violation]] = []
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    for change in changed_files(root, base):
        old_path, new_path = change.before, change.after
        old_lang, new_lang = _language(old_path), _language(new_path)
        if not new_path or not new_lang:
            if old_path and old_lang:
                deferred_base.append(old_path)
            continue
        if change.after_mode not in {"100644", "100755"}:
            raise ValueError(f"{new_path}: expected a regular file, mode {change.after_mode}")
        text = new.text(new_path)
        if text is None:
            raise ValueError(f"{new_path}: missing source")
        source = new.source(new_path, text, report_only=report_only)
        hits = [] if report_only else [(new_path, hit) for hit in source.violations()]
        match_language = old_path is not None and old_lang == new_lang
        old_text = (
            old.text(old_path)
            if old_path and old_lang and (hits or (report and match_language))
            else None
        )
        if report:
            older_lines = old_text.split("\n") if match_language and old_text is not None else []
            totals[new_lang].update(source.additions(older_lines))
        if old_path and old_lang and hits and old_text is not None:
            old_hits = old.violations(old_path, old_text)
            base_hits[old_path] = old_hits.copy()
            pending.extend(_remaining(hits, old_hits))
            carried.update(old_hits)
        else:
            if old_path and old_lang:
                deferred_base.append(old_path)
            pending.extend(hits)
    if report:
        _report(totals)

    pending.sort(key=lambda item: (item[0], item[1].line))
    pending = list(_remaining(pending, carried))
    if pending:
        anchors = {_anchor(_identity(hit)) for _, hit in pending}
        pending_paths = {path for path, _ in pending}
        for path in deferred_base:
            old_text = old.text(path)
            if old_text is not None and any(anchor in old_text for anchor in anchors):
                old_hits = old.violations(path, old_text)
                if path in pending_paths:
                    base_hits[path] = old_hits.copy()
                carried.update(old_hits)
        pending = list(_remaining(pending, carried))
    if pending:
        try:
            ref = _resolve_ref(root, "origin/master" if base else "MERGE_HEAD")
        except ValueError:
            return pending
        if ref != old.revision:
            pending = list(_merge_remaining(pending, Snapshot(root, ref, blobs), base_hits))
    return pending


def _check(
    root: Path, base: str | None, *, report: bool, report_only: bool, warn_only: bool
) -> int:
    if base is not None:
        try:
            revision = _resolve_ref(root, base)
            base = git(root, "merge-base", revision, "HEAD").decode().strip()
        except ValueError as exc:
            raise ValueError(f"cannot resolve base {base!r}: {exc}") from exc
    with BlobReader(root) as blobs:
        pending = _scan(root, base, blobs, report=report, report_only=report_only)
    if warn_only:
        _warn(pending)
        return 0
    for path, hit in pending:
        location = f"{path}:{hit.line}"
        print(f"{location}: {hit.message} (docs/engineering/comments.md)", file=sys.stderr)
    return int(bool(pending))


def _warn(pending: list[tuple[str, Violation]]) -> None:
    if not pending:
        return
    rows = ["### Comment standard warnings", ""]
    for path, hit in pending:
        display = path.replace("\r", r"\r").replace("\n", r"\n")
        escaped = path.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        escaped = escaped.replace(":", "%3A").replace(",", "%2C")
        message = f"{hit.message} (docs/engineering/comments.md)"
        print(f"::warning file={escaped},line={hit.line}::{message}")
        rows.append(f"- <code>{html.escape(display)}:{hit.line}</code> {html.escape(message)}")
    _append_summary("\n".join(rows) + "\n")


def _report(totals: dict[str, Counter[str]]) -> None:
    rows = [
        "### Added comment density",
        "",
        "| Language | Comment lines | Docstring lines | Code lines | Comment and docstring share |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for language, counts in sorted(totals.items()):
        prose = counts["comment"] + counts["docstring"]
        total = counts.total()
        share = f"{prose / total:.1%}" if total else "0.0%"
        rows.append(
            f"| {language} | {counts['comment']} | {counts['docstring']} |"
            f" {counts['code']} | {share} |"
        )
    report = "\n".join(rows) + "\n"
    print(report, end="")
    _append_summary(report)


def _append_summary(report: str) -> None:
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        try:
            with Path(summary).open("a", encoding="utf-8") as handle:
                handle.write(report + "\n")
        except OSError as exc:
            print(f"check_comments: could not write job summary: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--base", metavar="REV")
    scope.add_argument("--staged", action="store_true")
    parser.add_argument("--base-ref", metavar="NAME")
    parser.add_argument(
        "--report", action="store_true", help="show density without checking limits"
    )
    args = parser.parse_args(argv)
    if not (args.base is not None or args.staged or args.report):
        parser.error("specify --base, --staged or --report")
    if args.base_ref is not None and args.base is None:
        parser.error("--base-ref requires --base")
    if args.base_ref is not None and (not args.base_ref or any(map(str.isspace, args.base_ref))):
        parser.error("--base-ref must name a branch")
    targets_master = args.base_ref is None or args.base_ref.rsplit("/", 1)[-1] == "master"
    base = None if args.staged else args.base if args.base is not None else "HEAD^"
    try:
        report = args.report or bool(os.environ.get("GITHUB_STEP_SUMMARY"))
        return _check(
            root or Path.cwd(),
            base,
            report=report,
            report_only=args.report,
            warn_only=not targets_master,
        )
    except (ValueError, OSError, RecursionError) as exc:
        print(f"check_comments: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
