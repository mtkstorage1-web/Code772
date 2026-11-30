"""Deterministic token estimation, truncation and savings telemetry.

Budget unit
-----------
All budgets (Thinker 900, Worker 450, handoff <350) are expressed in
*estimated tokens* as computed by :func:`estimate_tokens`. No tokenizer
dependency is used; instead the estimate is a deliberately conservative upper
bound for the byte-level BPE tokenizers behind all three CLIs:

* ASCII text costs ``ceil(ascii_chars / 4)``, with a floor of 0.75 tokens per
  whitespace-separated word;
* every non-ASCII code point costs its full UTF-8 byte length (a byte-level BPE
  can never need more than one token per byte), so emoji / CJK text can no
  longer slip past a budget the way a 4-characters-per-token heuristic allows.

Truncation enforces ``estimate_tokens(result) <= budget`` exactly.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_WORD_RE = re.compile(r"\S+")
ELLIPSIS = " …"


def estimate_tokens(text: str | None) -> int:
    """Estimate the token count of ``text`` deterministically and conservatively."""
    if not text:
        return 0
    if text.isascii():
        ascii_len, extra = len(text), 0
    else:
        ascii_len = extra = 0
        for ch in text:
            if ch < "\x80":
                ascii_len += 1
            else:
                extra += len(ch.encode("utf-8", errors="surrogatepass"))
    by_chars = math.ceil(ascii_len / 4)
    by_words = math.ceil(len(_WORD_RE.findall(text)) * 0.75)
    return max(by_chars, by_words, 1) + extra


def truncate_to_tokens(text: str, budget: int) -> str:
    """Truncate ``text`` so that ``estimate_tokens(result) <= budget``.

    Finds the longest fitting prefix by binary search, then backs off to a line
    or word boundary when one is close, and appends an ellipsis.
    """
    if budget <= 0 or not text:
        return ""
    if estimate_tokens(text) <= budget:
        return text

    def fits(n: int) -> bool:
        cut = text[:n].rstrip()
        return bool(cut) and estimate_tokens(cut + ELLIPSIS) <= budget

    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    if lo <= 0:
        return ""
    cut = text[:lo]
    boundary = max(cut.rfind("\n"), cut.rfind(" "))
    if boundary > lo * 0.6:
        cut = cut[:boundary]
    cut = cut.rstrip()
    if not cut:
        return ""
    result = cut + ELLIPSIS
    return result if estimate_tokens(result) <= budget else ""


@dataclass(slots=True)
class TokenTelemetry:
    """Tracks raw (vault + history) tokens vs injected tokens across turns."""

    raw_tokens: int = 0
    injected_tokens: int = 0
    turns: int = 0
    last_raw: int = 0
    last_injected: int = 0

    def record(self, raw: int, injected: int) -> None:
        raw = max(0, int(raw))
        injected = max(0, int(injected))
        self.raw_tokens += raw
        self.injected_tokens += injected
        self.last_raw = raw
        self.last_injected = injected
        self.turns += 1

    @property
    def saved_tokens(self) -> int:
        return max(0, self.raw_tokens - self.injected_tokens)

    @property
    def pct_saved(self) -> float:
        if self.raw_tokens <= 0:
            return 0.0
        return 100.0 * self.saved_tokens / self.raw_tokens

    def reset(self) -> None:
        self.raw_tokens = self.injected_tokens = self.turns = 0
        self.last_raw = self.last_injected = 0

    def summary(self) -> str:
        if self.turns == 0:
            return "saved —"
        return f"saved {self.pct_saved:.0f}% ({format_tokens(self.saved_tokens)} tok)"


def format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def budget_bar(used: int, budget: int, width: int = 20) -> str:
    """Render a unicode budget bar like ``█████░░░░░``."""
    if budget <= 0:
        return "░" * width
    frac = min(1.0, max(0.0, used / budget))
    filled = round(frac * width)
    return "█" * filled + "░" * (width - filled)
