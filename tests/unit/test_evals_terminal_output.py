"""What `python -m evals` prints to a terminal. A case's input, a judge's
reason and a draw's position are text a model or a room wrote; a raw escape in
one would move the cursor, clear the screen or retitle the window of whoever
reads the output. They are printed with their control characters shown, never
interpreted, and the line structure is kept.
"""

from __future__ import annotations

from evals.terminal import terminal_safe


def test_control_characters_and_escapes_are_shown_not_interpreted() -> None:
    raw = "a\x1b[2Jb\x07c\rd\x9b31me\x08"
    assert terminal_safe(raw) == "a\\x1b[2Jb\\x07c\\x0dd\\x9b31me\\x08"
    assert "\x1b" not in terminal_safe(raw)


def test_newlines_and_tabs_are_kept_so_the_layout_survives() -> None:
    assert terminal_safe("one\n\ttwo\n") == "one\n\ttwo\n"
