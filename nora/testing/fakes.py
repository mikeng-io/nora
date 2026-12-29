"""In-memory doubles for the ports. Bound by `tests/contract/`."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from nora.domain.computer import (
    BytesResult,
    FileEntry,
    FileResult,
    ListResult,
    OpResult,
    RunResult,
    SandboxStatus,
    ScopeProcess,
    StateFile,
    StateResult,
    TmuxSession,
)
from nora.domain.latch import DegradeLatch
from nora.domain.models import (
    ConversationTarget,
    NormalizedMessage,
)
from nora.domain.ports import (
    AdapterHealth,
    LinkPreview,
    Mention,
    OutboundAttachment,
    PlatformIdentity,
    ReactionResult,
    SendResult,
    TextStyle,
)
from nora.domain.tool_call_log import ToolCallLogEntry, normalise_tool_call_log_entry
from nora.domain.utf16 import utf16_len
from nora.testing.blobs import FakeBlobStore as FakeBlobStore
from nora.testing.computer import (
    FakeBrowserRunner as FakeBrowserRunner,
)
from nora.testing.computer import (
    FakeBrowserTabStore as FakeBrowserTabStore,
)
from nora.testing.computer import (
    FakeComputeBackend as FakeComputeBackend,
)
from nora.testing.computer import (
    FakeComputeJobStore as FakeComputeJobStore,
)
from nora.testing.computer import (
    FakeComputerEventStore as FakeComputerEventStore,
)
from nora.testing.computer import (
    FakeComputerExportStore as FakeComputerExportStore,
)
from nora.testing.computer import (
    FakeComputerSessionStore as FakeComputerSessionStore,
)
from nora.testing.computer import (
    FakeComputerTaskStore as FakeComputerTaskStore,
)
from nora.testing.computer import (
    FakeScopeEndpoints as FakeScopeEndpoints,
)
from nora.testing.documents import FakeDocumentStore as FakeDocumentStore
from nora.testing.geo import (
    FakeGeocodeCacheStore as FakeGeocodeCacheStore,
)
from nora.testing.geo import (
    FakeReverseGeocoder as FakeReverseGeocoder,
)
from nora.testing.media import (
    FakeMediaDescriptionStore as FakeMediaDescriptionStore,
)
from nora.testing.media import (
    FakeMediaInterpreter as FakeMediaInterpreter,
)
from nora.testing.media import (
    FakeMediaObjectStore as FakeMediaObjectStore,
)
from nora.testing.media import (
    FakeMediaSource as FakeMediaSource,
)
from nora.testing.media import (
    FakeTranscriber as FakeTranscriber,
)
from nora.testing.media import (
    FakeVideoReadingStore as FakeVideoReadingStore,
)
from nora.testing.records import (
    FakeRecordStore as FakeRecordStore,
)
from nora.testing.records import (
    FakeRosterSource as FakeRosterSource,
)
from nora.testing.records import (
    transcript_rows as transcript_rows,
)
from nora.testing.social import (
    FakeInstagramAccountLookup as FakeInstagramAccountLookup,
)
from nora.testing.social import (
    FakeSocialProvider as FakeSocialProvider,
)
from nora.testing.social import (
    FakeSocialSubjectIndex as FakeSocialSubjectIndex,
)
from nora.testing.stream_redis import FakeStreamRedis as FakeStreamRedis


class FakeAdapter(DegradeLatch):
    """Parse only group messages inline because testing cannot import platform. Direct callers need
    public parsing without SSE, so listen does nothing. Keep the account for parsing and resolved
    primary identity."""

    platform = "signal"

    def __init__(
        self, *, succeed: bool = True, account: str = "", react_fails: bool = False,
    ) -> None:
        self.sent: list[tuple[ConversationTarget, str]] = []
        # Parallel to `sent`, one entry per send (see `send`'s docstring).
        self.sent_mentions: list[tuple[Mention, ...]] = []
        self.sent_styles: list[tuple[TextStyle, ...]] = []
        self.sent_previews: list[LinkPreview | None] = []
        self.reactions: list[tuple[ConversationTarget, str, str, int, str, bool]] = []
        self._succeed = succeed
        self._react_fails = react_fails
        self._account = account

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=self.platform, primary=self._account or "nora")

    async def listen(self, on_event) -> None:
        return None

    async def parse(self, raw_event: dict) -> NormalizedMessage | None:
        if (raw_event or {}).get("method") != "receive":
            return None
        env = ((raw_event.get("params") or {}).get("envelope")) or {}
        data = env.get("dataMessage")
        if not isinstance(data, dict):
            return None
        group_id = (data.get("groupInfo") or {}).get("groupId")
        if not group_id:
            return None
        source = env.get("source") or ""
        if self._account and source == self._account:
            return None
        text = (data.get("message") or "").strip()
        if not text:
            return None
        return NormalizedMessage(
            platform="signal", conversation_id=group_id, conversation_type="group",
            sender_id=source, sender_name=env.get("sourceName") or None,
            timestamp=int(env.get("timestamp") or data.get("timestamp") or 0),
            body=text, raw=raw_event,
        )

    async def send(
        self,
        target: ConversationTarget,
        text: str,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: object | None = None,
    ) -> SendResult:
        """Preserve target and text pairs for existing assertions. Record decorations at matching
        indices to verify delivery. Drop invalid style ranges because signal-cli rejects the
        entire send for one bad range."""
        self.sent.append((target, text))
        self.sent_mentions.append(tuple(mentions))
        limit = utf16_len(text)
        self.sent_styles.append(tuple(
            style for style in styles
            if style.start >= 0 and style.length > 0
            and style.start + style.length <= limit
        ))
        self.sent_previews.append(preview)
        return SendResult(ok=self._succeed)

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        """Match the keyword-only reaction contract even though parsing differs. Simulate rejection
        on a working platform so the reply must still proceed."""
        self.reactions.append(
            (target, emoji, to_author, to_timestamp, to_message_id, remove)
        )
        return ReactionResult(ok=not self._react_fails)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform=self.platform, connected=True, last_event_age_seconds=0.0)

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.sent]




class FakeLinkPreviewSource:
    """Require a known, reachable HTTP(S) page with a title because preview titles are mandatory.
    Unknown URLs and outages give no card. Record requests to verify at most one fetch per linked
    message."""

    def __init__(
        self,
        pages: dict[str, LinkPreview] | None = None,
        *,
        unavailable: bool = False,
    ) -> None:
        self.pages = dict(pages or {})
        self.unavailable = unavailable
        self.requested: list[str] = []

    async def preview_for(self, *, url: str) -> LinkPreview | None:
        self.requested.append(url)
        if self.unavailable:
            return None
        if not _fetchable(url):
            return None
        preview = self.pages.get(url)
        if preview is None or not preview.title:
            return None
        return preview


def _fetchable(url: str) -> bool:
    """Check scheme and obviously nonglobal hosts offline. Only production resolves addresses."""
    scheme, _, rest = url.partition("://")
    if scheme not in ("http", "https"):
        return False
    host = rest.split("/")[0].split(":")[0].lower()
    private = ("localhost", "127.", "10.", "192.168.", "169.254.", "0.")
    return not (host.startswith(private) or host.endswith(".local"))




class FakeToolCallLogStore:

    def __init__(self) -> None:
        self._entries: list[ToolCallLogEntry] = []

    async def append(self, entry: ToolCallLogEntry) -> None:
        self._entries.append(normalise_tool_call_log_entry(entry))

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
    ) -> list[ToolCallLogEntry]:
        rows = [
            e for e in self._entries
            if e.conversation_id == conversation_id and e.created_at >= since
        ]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]




class FakeSandboxRuntime:
    """Match computerd file rules, increasing mtimes and hidden dot paths. Commands never execute
    and default to empty success. Start tmux explicitly, with None for unknown listings. No file
    deletion or job killing."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self.files_by_scope: dict[str, dict[str, bytes]] = {}
        self.mtimes: dict[str, dict[str, datetime]] = {}
        self.tmux_by_scope: dict[str, dict[str, TmuxSession]] = {}
        self.tmux_unknown = False
        # Processes a scope's user owns, as computerd reads them from /proc:
        # only what a test starts with `start_process` (the fake runs
        # nothing). `processes_unknown = True` is a /proc it cannot read.
        self.processes_by_scope: dict[str, list[ScopeProcess]] = {}
        self.processes_unknown = False
        self._clock = clock or (lambda: datetime.now(UTC))
        self._last_mtime: datetime | None = None
        self.runs: list[tuple[str, str]] = []
        # Every `run` call as it arrived, refused ones included: what a test
        # reads to see the timeout and the reserved `limits` slot.
        self.run_calls: list[dict[str, object]] = []
        self.down = False
        # Set to an unset `asyncio.Event` to make `run` wait on it: a slow
        # command a test can cancel mid-call.
        self.hold: asyncio.Event | None = None
        self._scripted: dict[str, RunResult] = {}

    def script(self, command: str, result: RunResult) -> None:
        self._scripted[command] = result

    def _refusal(self, scope: str, path: str | None = None) -> SandboxStatus | None:
        if self.down:
            return SandboxStatus.UNAVAILABLE
        if not re.fullmatch(r"[0-9a-f]{16,64}", scope):
            return SandboxStatus.DENIED
        if path is not None and _fake_path(path) is None:
            return SandboxStatus.DENIED
        return None

    async def run(
        self, *, scope: str, command: str, timeout_s: float,
        limits: Mapping[str, int] | None = None,
    ) -> RunResult:
        self.run_calls.append({"scope": scope, "command": command,
                               "timeout_s": timeout_s, "limits": limits})
        if (refusal := self._refusal(scope)) is not None:
            return RunResult(status=refusal, reason="fake refusal")
        self.runs.append((scope, command))
        if self.hold is not None:
            await self.hold.wait()
        return self._scripted.get(command, RunResult(status=SandboxStatus.OK, exit_code=0))

    async def read(
        self, *, scope: str, path: str, offset: int = 0, limit: int | None = None,
    ) -> FileResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return FileResult(status=refusal, reason="fake refusal")
        if (conflict := self._conflict(scope, path, reading=True)) is not None:
            return FileResult(status=conflict, reason="fake conflict")
        data = self.files_by_scope.get(scope, {}).get(_fake_path(path) or "")
        if data is None:
            return FileResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        digest = hashlib.sha256(data).hexdigest()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return FileResult(status=SandboxStatus.OK, binary=True, size=len(data), sha256=digest)
        lines = text.splitlines(keepends=True)
        chosen = "".join(lines[max(offset, 0):])
        # computerd's rule: absent or not positive means its ceiling.
        cap = limit if limit is not None and limit > 0 else FAKE_MAX_READ_CHARS
        cap = min(cap, FAKE_MAX_READ_CHARS)
        return FileResult(
            status=SandboxStatus.OK, content=chosen[:cap], size=len(data), sha256=digest,
            truncated=len(chosen) > cap, lines_total=len(lines),
        )

    async def write_text(self, *, scope: str, path: str, content: str) -> OpResult:
        return await self.put(scope=scope, path=path, data=content.encode("utf-8"))

    async def edit(self, *, scope: str, path: str, old: str, new: str) -> OpResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return OpResult(status=refusal, reason="fake refusal")
        if not old:
            return OpResult(status=SandboxStatus.DENIED, reason="old must be non-empty")
        key = _fake_path(path) or ""
        data = self.files_by_scope.get(scope, {}).get(key)
        if data is None:
            return OpResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        text = data.decode("utf-8")
        count = text.count(old)
        if count == 0:
            return OpResult(status=SandboxStatus.NOTHING_FOUND, reason="old text not found")
        if count > 1:
            return OpResult(
                status=SandboxStatus.DENIED, reason=f"old text matches {count} places",
            )
        return await self.put(scope=scope, path=path, data=text.replace(old, new, 1).encode())

    async def files(self, *, scope: str, pattern: str = "**/*") -> ListResult:
        if (refusal := self._refusal(scope)) is not None:
            return ListResult(status=refusal, reason="fake refusal")
        entries = tuple(
            FileEntry(path=p, size=len(d))
            for p, d in sorted(self.files_by_scope.get(scope, {}).items())
            if _fake_matches(p, pattern)
        )
        status = SandboxStatus.OK if entries else SandboxStatus.NOTHING_FOUND
        return ListResult(status=status, entries=entries)

    async def fetch(self, *, scope: str, path: str, max_bytes: int) -> BytesResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return BytesResult(status=refusal, reason="fake refusal")
        data = self.files_by_scope.get(scope, {}).get(_fake_path(path) or "")
        if data is None:
            return BytesResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        if len(data) > max_bytes:
            return BytesResult(status=SandboxStatus.DENIED, reason="file is over the cap")
        digest = hashlib.sha256(data).hexdigest()
        return BytesResult(status=SandboxStatus.OK, data=data, sha256=digest)

    async def put(self, *, scope: str, path: str, data: bytes) -> OpResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return OpResult(status=refusal, reason="fake refusal")
        if (conflict := self._conflict(scope, path, reading=False)) is not None:
            return OpResult(status=conflict, reason="fake conflict")
        stored = self.files_by_scope.setdefault(scope, {})
        key = _fake_path(path) or ""
        before = stored.get(key)
        stored[key] = data
        self.mtimes.setdefault(scope, {})[key] = self._stamp()
        digest = hashlib.sha256(data).hexdigest()
        return OpResult(
            status=SandboxStatus.OK, size=len(data), sha256=digest,
            previous_sha256=hashlib.sha256(before).hexdigest() if before is not None else None,
        )

    def start_tmux(
        self, scope: str, name: str, *, running: bool = True,
        created: datetime | None = None,
    ) -> None:
        self.tmux_by_scope.setdefault(scope, {})[name] = TmuxSession(
            name=name, created=created or self._clock(), attached=False, running=running,
        )

    def start_process(
        self, scope: str, command: str, *, pid: int | None = None,
        started: datetime | None = None,
    ) -> None:
        """A process owned by `scope`'s user, running until `stop_process`
        (a `nohup … &` job: no tmux session)."""
        procs = self.processes_by_scope.setdefault(scope, [])
        at = started or self._clock()
        procs.append(ScopeProcess(
            pid=pid if pid is not None else 1000 + len(procs), command=command[:80],
            started=at, elapsed_seconds=max(0, int((self._clock() - at).total_seconds())),
        ))

    def stop_process(self, scope: str, pid: int) -> None:
        self.processes_by_scope[scope] = [
            p for p in self.processes_by_scope.get(scope, []) if p.pid != pid
        ]

    async def state(self, *, scope: str) -> StateResult:
        if (refusal := self._refusal(scope)) is not None:
            return StateResult(status=refusal, reason="fake refusal")
        stamped = self.mtimes.get(scope, {})
        visible = [
            StateFile(path=p, size=len(d), mtime=stamped[p])
            for p, d in self.files_by_scope.get(scope, {}).items()
            if not any(part.startswith(".") for part in p.split("/"))
            and not any(part in FAKE_STATE_SKIP_DIRS for part in p.split("/")[:-1])
        ]
        visible.sort(key=lambda f: (f.mtime, f.path), reverse=True)
        tmux = None if self.tmux_unknown else tuple(
            sorted(self.tmux_by_scope.get(scope, {}).values(), key=lambda t: t.created)
        )
        procs = sorted(self.processes_by_scope.get(scope, []), key=lambda p: p.started,
                       reverse=True)
        return StateResult(
            status=SandboxStatus.OK, files=tuple(visible[:FAKE_MAX_STATE_FILES]),
            tmux=tmux, tmux_reason="tmux is not installed" if tmux is None else None,
            processes=None if self.processes_unknown else tuple(
                procs[:FAKE_MAX_STATE_PROCESSES]),
            processes_truncated=(not self.processes_unknown
                                 and len(procs) > FAKE_MAX_STATE_PROCESSES),
            processes_reason="/proc could not be read" if self.processes_unknown else None,
        )

    def _stamp(self) -> datetime:
        now = self._clock()
        if self._last_mtime is not None and now <= self._last_mtime:
            now = self._last_mtime + timedelta(microseconds=1)
        self._last_mtime = now
        return now

    def _conflict(self, scope: str, path: str, *, reading: bool) -> SandboxStatus | None:
        """Reject file ancestors and directory targets because paths cannot be both."""
        key = _fake_path(path) or ""
        stored = self.files_by_scope.get(scope, {})
        parts = key.split("/")
        if any("/".join(parts[:i]) in stored for i in range(1, len(parts))):
            return SandboxStatus.DENIED
        if any(other.startswith(key + "/") for other in stored):
            return SandboxStatus.DENIED
        return None

def _fake_matches(rel: str, pattern: str) -> bool:
    """computerd's `_matches`: no pattern, `*`, `**` or `**/*` list everything."""
    if pattern in ("", "*", "**", "**/*"):
        return True
    name = rel.rsplit("/", 1)[-1]
    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:])

FAKE_MAX_READ_CHARS = 200_000  # computerd's MAX_READ_CHARS
FAKE_MAX_STATE_FILES = 50  # computerd's MAX_STATE_FILES
FAKE_MAX_STATE_PROCESSES = 20  # computerd's MAX_STATE_PROCESSES
FAKE_STATE_SKIP_DIRS = frozenset({"node_modules", "__pycache__"})  # STATE_SKIP_DIRS


def _fake_path(path: str) -> str | None:
    """Require relative paths confined after normalization, as computerd does."""
    if not path or path.startswith("/") or "\x00" in path:
        return None
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)
