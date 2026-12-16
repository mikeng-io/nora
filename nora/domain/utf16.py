"""Share UTF-16 range arithmetic because supplementary characters occupy two wire units but one
Python position. Render markdown before delivery checks so guards see final text. Keep offsets
here so formatting and mention handling do not import each other.
"""

from __future__ import annotations


def utf16_len(text: str) -> int:
    """Use the encoder's UTF-16 unit count because Python length shifts every Signal range after
    a non-BMP character and Signal silently renders the wrong span.
    """
    # utf-16-le, not utf-16: the plain codec prepends a BOM, adding one unit.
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
    # Past the end degrades to len(text) rather than raising: the caller is mid-send.
    return len(text)
