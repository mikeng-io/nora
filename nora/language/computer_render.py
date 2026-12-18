"""Render bounded newest-first computer activity including detached jobs and instance IDs. Date even
overflow rows so staleness is observable. Drop oldest lines across sections first and report
count and newest omitted date. Estimate CJK conservatively and escape collapsed lines so commands
and objectives cannot forge entries."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from nora.domain.composed import compose_body

from ..domain.blocks import ContextBlock, render_bullets
from ..domain.computer_context import ComputerView, SessionLine
from ..domain.computer_sessions import progress_text
from ..domain.prompt import evidence_time


@dataclass(frozen=True)
class _Line:
    text: str
    at: datetime | None  # None: a summary line, never dropped by the ceiling


#: Why a task stopped, in words that cannot be read as work lost: an expiry
#: never deletes a file or ends a job.
_WHY_STOPPED = {
    "idle": "no activity; files kept",
    "jobs_ended": "its tmux jobs ended; files kept",
    "running_past_limit": "no activity for days while a job ran; the job was left running",
}


def estimate_tokens(text: str) -> int:
    """A deliberately high token estimate: ASCII runs about four characters a
    token (counted as three), anything else about one."""
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    # Offset timestamps take about 15 tokens each, twice the plain ASCII estimate.
    times = re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:\d\d", text)
    return -(-ascii_chars // 3) + (len(text) - ascii_chars) + 7 * len(times)


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _session(line: SessionLine, now: datetime, *, lapsed: bool) -> _Line:
    s = line.session
    objective = f'"{s.objective}"' if s.objective else "(no message)"
    if lapsed:
        why = _WHY_STOPPED.get(s.expired_reason or "", "stopped")
        head = f"lapsed task, stopped {evidence_time(s.expired_at or s.updated_at, now)} ({why})"
    else:
        head = f"open task, {line.shown}, last active {evidence_time(s.last_activity_at, now)}"
    progress = (progress_text(line.progress, now=now, stable=True) if line.progress is not None
                else "progress unknown: its record could not be read")
    if s.resume_prefix:
        progress += f"; resume files under {s.resume_prefix} (old absolute paths are historical)"
    return _Line(f"{head} · opened {evidence_time(s.created_at, now)} · {objective} · {progress}",
                 s.last_activity_at if not lapsed else (s.expired_at or s.updated_at))


def _more(n: int, what: str, oldest: datetime, now: datetime) -> _Line:
    return _Line(f"+{n} more {what}, the oldest {evidence_time(oldest, now)}", None)


def render_computer(view: ComputerView | None) -> ContextBlock | None:
    """The block, or None when there is no view (the room is not using the
    computer, or `[computer]` is off)."""
    if view is None:
        return None
    now, caps = view.now, view.caps
    lines: list[_Line] = []

    shown = view.open_sessions[: caps.max_open_sessions]
    lines += [_session(s, now, lapsed=False) for s in shown]
    rest = view.open_sessions[caps.max_open_sessions:]
    if rest:
        lines.append(_more(len(rest), "open tasks",
                           min(s.session.last_activity_at for s in rest), now))

    lapsed = view.lapsed_sessions[: caps.max_lapsed_sessions]
    lines += [_session(s, now, lapsed=True) for s in lapsed]
    rest = view.lapsed_sessions[caps.max_lapsed_sessions:]
    if rest:
        lines.append(_more(len(rest), "lapsed tasks",
                           min(s.session.expired_at or s.session.updated_at for s in rest),
                           now))

    # Show scoped tasks before their tabs when stores exist. The short task ID must match the
    # browse, capture and cancel arguments.
    if view.tasks_unavailable:
        lines.append(_Line("queued tasks could not be read", None))
    if view.tasks is not None:
        for task in view.tasks:
            note = f" · {task.note}" if task.note else ""
            lines.append(_Line(
                f"task {task.task_id} · {task.kind} · {task.status}{note} · "
                f"queued {evidence_time(task.created, now)}", task.created))
    if view.tabs_unavailable:
        lines.append(_Line("browser tabs could not be read", None))
    if view.tabs is not None:
        for tab in view.tabs:
            where = tab.url or "about:blank"
            if tab.status == "open" and tab.expires_in is not None:
                expiry = now + timedelta(seconds=tab.expires_in)
                state = f"open, expires {evidence_time(expiry, now)} if idle"
            else:
                state = tab.status + (f" ({tab.reason})" if tab.reason else "")
            via = ", a popup it opened" if tab.via == "popup" else ""
            title = f'"{tab.title}" · ' if tab.title else ""
            did = (f" · last op {tab.last_op} {tab.last_result}".rstrip()
                   if tab.last_op else "")
            lines.append(_Line(
                f"browser tab of task {tab.task_id}{via} · {state} · "
                f"{title}{where}{did} · active {evidence_time(tab.last_activity, now)}",
                tab.last_activity))

    # The instance binds the handles. The clock carries this read's observation number.
    if view.instance:
        lines.append(_Line(f"computer instance {view.instance}", None))
    if not view.machine_read:
        lines.append(_Line("the computer itself could not be read", None))
    else:
        tmux = sorted(view.tmux or (), key=lambda tm: (tm.created, tm.name), reverse=True)
        for tm in tmux[: caps.max_tmux]:
            state = "running" if tm.running else "idle, nothing running"
            started = evidence_time(tm.created, now)
            lines.append(_Line(f'tmux "{tm.name}" · {state} · started {started}', tm.created))
        if len(tmux) > caps.max_tmux:
            lines.append(_more(len(tmux) - caps.max_tmux, "tmux sessions",
                               min(tm.created for tm in tmux[caps.max_tmux:]), now))
        if view.tmux is None:
            lines.append(_Line("running jobs could not be listed", None))
        # Processes the room's user owns, jobs with or without tmux. The
        # command is as given: `render_bullets` escapes every line once.
        procs = view.processes or ()
        for proc in procs[: caps.max_processes]:
            lines.append(_Line(f"process {proc.pid} `{proc.command}` · running · "
                               f"started {evidence_time(proc.started, now)}", proc.started))
        if len(procs) > caps.max_processes:
            lines.append(_more(len(procs) - caps.max_processes, "processes",
                               min(p.started for p in procs[caps.max_processes:]), now))
        if view.processes is None:
            lines.append(_Line("running processes could not be listed", None))
        for f in view.files[: caps.max_files]:
            changed = evidence_time(f.mtime, now)
            lines.append(_Line(f"file {f.path} · {_size(f.size)} · changed {changed}",
                               f.mtime))
        if len(view.files) > caps.max_files:
            lines.append(_more(len(view.files) - caps.max_files, "recent files",
                               min(f.mtime for f in view.files[caps.max_files:]), now))

    for link in view.links[: caps.max_links]:
        title = f'"{link.title}"' if link.title else "(untitled)"
        made = "revised" if link.revised else "made"
        lines.append(_Line(f"link {title} · artifact_id {link.artifact_id} · {link.url} · "
                           f"from {link.path or '(unknown path)'} · {made} "
                           f"{evidence_time(link.at, now)}",
                           link.at))
    if len(view.links) > caps.max_links:
        lines.append(_more(len(view.links) - caps.max_links, "links",
                           min(link.at for link in view.links[caps.max_links:]), now))

    for r in view.runs[: caps.max_runs]:
        outcome = (f"exit {r.exit_code}" if r.exit_code is not None
                   else "did not finish" if r.finished else "still running or cut off")
        lines.append(_Line(f"ran `{r.command}` · {outcome} · {evidence_time(r.at, now)}", r.at))
    if len(view.runs) > caps.max_runs:
        lines.append(_more(len(view.runs) - caps.max_runs, "commands",
                           min(r.at for r in view.runs[caps.max_runs:]), now))

    lines = _within_ceiling(lines, caps.max_tokens, now)
    body = render_bullets([line.text for line in lines], mark="")
    if not body:
        return None
    return ContextBlock(name="computer", body=compose_body(body))


def _within_ceiling(lines: list[_Line], max_tokens: int, now: datetime) -> list[_Line]:
    """Drop the oldest item lines until the body fits, then say so."""
    def cost(kept: list[_Line], dropped: list[_Line]) -> int:
        # Measured on what is SENT: escaped and collapsed, `&` as `&amp;`.
        texts = [line.text for line in kept]
        if dropped:
            texts.append(_older(dropped, now).text)
        return estimate_tokens(render_bullets(texts, mark=""))

    kept: list[_Line] = list(lines)
    dropped: list[_Line] = []
    while cost(kept, dropped) > max_tokens:
        droppable = [line for line in kept if line.at is not None]
        if not droppable:
            break
        oldest = min(droppable, key=lambda line: line.at)  # type: ignore[arg-type, return-value]
        kept.remove(oldest)
        dropped.append(oldest)
    return kept + ([_older(dropped, now)] if dropped else [])


def _older(dropped: list[_Line], now: datetime) -> _Line:
    newest = max(line.at for line in dropped if line.at is not None)
    return _Line(f"+{len(dropped)} older lines left out, the newest of them "
                 f"{evidence_time(newest, now)}", None)
