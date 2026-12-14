"""Share UTF-16 range arithmetic because supplementary characters occupy two wire units but one
Python position. Render markdown before delivery checks so guards see final text. Keep offsets
here so formatting and mention handling do not import each other.
"""

from __future__ import annotations


def utf16_len(text: str) -> int:
    """Count encoded UTF-16 units so the codec defines surrogate handling in both directions."""
    return len(text.encode("utf-16-le")) // 2


def utf16_index(text: str, offset: int) -> int:
    """Resolve a UTF-16 offset before slicing because an earlier emoji can shift every later
    Python index.
    """
    units = 0
    for index, ch in enumerate(text):
        if units >= offset:
            return index
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(text)
