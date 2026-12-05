"""Check changed comments and docstrings against the engineering standard."""

from __future__ import annotations

import argparse
import ast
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

from scripts.comment_tools import Function, ToolDocstrings
from scripts.git_changes import blob, changed_files, git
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
        r"\b(?:(?<!is )(?<!are )(?<!be )(?<!being )used to|previously|formerly|"
        r"was (?:renamed|moved|removed))\b",
        re.I,
    ),
    "review or incident": re.compile(
        r"\b(?:the reviewer found|found in review|the fix|"
        r"(?<!linear )(?<!logistic )regression|incident)\b"
        r"(?![-_]| (?:analysis|coefficient|id|identifier|key|number|table|type|model))",
        re.I,
    ),
    "measurement narrative": re.compile(
        r"\b(?:we saw|benchmarked|(?:we|I|was|were) measured)\b"
        r"|^measured\s+(?!in\b|from\b|by\b)",
        re.I,
    ),
    "named test": re.compile(r"(?:\btests/[\w./-]+\.py\b|::test_\w+\b)"),
    "work item": re.compile(r"(?<![\w-])(?:TODO|FIXME|XXX|HACK)(?![\w-])"),
}
_STRING_START = re.compile(r"(?i)[ru]*('''|\"\"\"|['\"])")
_SLASH = re.compile(
    r"""(?P<quote>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')"""
    r"|(?P<raw>`(?:\\[\s\S]|[^`\\])*`)"
    r"|(?P<line>//[^\n]*)|(?P<block>/\*[\s\S]*?\*/)|(?P<open>/\*)"
    r"""|/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\n\\\["'])+/[dgimsuvy]*"""
)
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
    lexer = _TOML if language == "TOML" else _SLASH
    comments: dict[int, Line] = {}
    row, last = 1, 0
    for token in lexer.finditer(text):
        gap = text[last : token.start()]
        row += gap.count("\n")
        raw = token[0]
        start = text.rfind("\n", 0, token.start()) + 1
        if token.lastgroup == "open":
            raise ValueError(f"line {row}: unterminated block comment")
        if token.lastgroup in {"line", "block"} and not text[start : token.start()].strip():
            end = text.find("\n", token.end())
            tail = text[token.end() : end if end >= 0 else len(text)]
            if not tail.strip():
                for offset, part in enumerate(raw.split("\n")):
                    prose = part.lstrip().removeprefix("//").removeprefix("#")
                    prose = prose.removeprefix("/*").removesuffix("*/").lstrip().removeprefix("*")
                    comments[row + offset] = Line(row + offset, part, prose)
        row += raw.count("\n")
        last = token.end()
    return Source(text.split("\n"), comments, _groups(comments), [])


def _source(
    root: Path, revision: str | None, path: str, tools: ToolDocstrings, *, report_only: bool
) -> Source:
    try:
        data = blob(root, revision, path)
        language = LANGUAGES[Path(path).suffix]
        if language == "Python":
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
            text = io.TextIOWrapper(io.BytesIO(data), encoding=encoding).read()
            return _python(
                path, text, lambda: tools.lines.get(path, set()), report_only=report_only
            )
        return _other(data.decode("utf-8").replace("\r\n", "\n"), language)
    except (SyntaxError, ValueError, OSError, tokenize.TokenError) as exc:
        raise ValueError(f"{path} ({revision or 'index'}): {exc}") from exc


def _identity(hit: Violation) -> tuple[str, tuple[str, ...]]:
    return hit.category, hit.text


def _check(root: Path, base: str | None, *, report: bool, report_only: bool) -> int:
    if base is not None:
        try:
            commit = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
        except ValueError as exc:
            raise ValueError(f"cannot resolve base {base!r}: {exc}") from exc
        base = commit.decode().strip()
    before_ref, after_ref = (base, "HEAD") if base else ("HEAD", None)
    old_tools, new_tools = ToolDocstrings(root, before_ref), ToolDocstrings(root, after_ref)
    carried: Counter[tuple[str, tuple[str, ...]]] = Counter()
    pending: list[tuple[str, Violation]] = []
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    for change in changed_files(root, base):
        old_path, new_path = change.before, change.after
        old_lang = LANGUAGES.get(Path(old_path).suffix) if old_path else None
        new_lang = LANGUAGES.get(Path(new_path).suffix) if new_path else None
        old_hits: Counter[tuple[str, tuple[str, ...]]] = Counter()
        old_lines: list[str] = []
        if old_path and old_lang and (not report_only or new_lang):
            old = _source(root, before_ref, old_path, old_tools, report_only=report_only)
            old_lines = old.lines
            if not report_only:
                old_hits.update(map(_identity, old.violations()))
        if new_path and new_lang:
            if change.after_mode not in {"100644", "100755"}:
                raise ValueError(f"{new_path}: expected a regular file, mode {change.after_mode}")
            new = _source(root, after_ref, new_path, new_tools, report_only=report_only)
            if report:
                totals[new_lang].update(new.additions(old_lines if old_lang == new_lang else []))
            if not report_only:
                for hit in new.violations():
                    key = _identity(hit)
                    if old_hits[key]:
                        old_hits[key] -= 1
                    else:
                        pending.append((new_path, hit))
        carried.update(old_hits)
    if report:
        _report(totals)
    errors = 0
    for path, hit in sorted(pending, key=lambda item: (item[0], item[1].line)):
        key = _identity(hit)
        if carried[key]:
            carried[key] -= 1
        else:
            location = f"{path}:{hit.line}"
            print(f"{location}: {hit.message} (docs/engineering/comments.md)", file=sys.stderr)
            errors += 1
    return int(bool(errors))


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
    parser.add_argument(
        "--report", action="store_true", help="show density without checking limits"
    )
    args = parser.parse_args(argv)
    if not (args.base is not None or args.staged or args.report):
        parser.error("specify --base, --staged or --report")
    base = None if args.staged else args.base if args.base is not None else "HEAD^"
    try:
        report = args.report or bool(os.environ.get("GITHUB_STEP_SUMMARY"))
        return _check(root or Path.cwd(), base, report=report, report_only=args.report)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"check_comments: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
