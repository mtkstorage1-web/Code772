"""Neutralise untrusted retrieved text (vault notes, handoffs) before it enters a prompt.

Lives outside :mod:`code772.orchestrator` so the memory layer can sanitise text
*before* token budgeting: the sanitised form is what gets counted, so a packed
Context Pack can never grow past its budget when it is wrapped into a prompt.
``sanitize_data`` is idempotent.
"""

from __future__ import annotations

import re

_DATA_TAG_RE = re.compile(r"</?\s*(memory|handoff|request|untrusted[\w-]*)\b[^>]*>", re.IGNORECASE)
_BLOCK_OPEN_RE = re.compile(r"(```|~~~)[ \t]*(dispatch|memory)\b", re.IGNORECASE)


def sanitize_data(text: str) -> str:
    """Neutralise retrieved text so it cannot close its data section or smuggle control blocks."""
    text = _DATA_TAG_RE.sub(lambda m: m.group(0).replace("<", "‹").replace(">", "›"), text)
    return _BLOCK_OPEN_RE.sub(lambda m: f"{m.group(1)}text ({m.group(2).lower()} example)", text)
