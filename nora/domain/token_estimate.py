"""How many tokens a text comes to, without a tokenizer."""

import re


def estimate_tokens(text: str) -> int:
    """A deliberately high token estimate: ASCII runs about four characters a
    token (counted as three), anything else about one."""
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    # Offset timestamps take about 15 tokens each, twice the plain ASCII estimate.
    times = re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:\d\d", text)
    return -(-ascii_chars // 3) + (len(text) - ascii_chars) + 7 * len(times)
