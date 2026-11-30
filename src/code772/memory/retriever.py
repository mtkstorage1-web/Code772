"""3-tier progressive-disclosure Context Pack builder and session handoff distiller.

Tier 0 — tiny index header: active project summary + top candidate note titles.
Tier 1 — heading-sliced FTS5/BM25 sections, boosted by tags, 1-hop wikilinks and recency.
Tier 2 — explicitly pinned notes / ``@note`` references.

Budgets are hard caps: ``estimate_tokens(pack.text) <= budget`` always holds.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from code772.memory.indexer import Indexer, SectionHit, query_terms
from code772.memory.vault import Vault
from code772.models import ChatMessage, SessionState
from code772.sanitize import sanitize_data
from code772.tokens import TokenTelemetry, estimate_tokens, truncate_to_tokens

# @note, @note#heading, @"note with spaces", @"note with spaces#heading"
# Quoted refs keep their content verbatim (a literal trailing "." is preserved) and may be
# followed by any punctuation, including a sentence period. Unquoted refs are a single
# token of word characters, ``./-`` and an optional ``#heading`` (no spaces); trailing
# sentence periods are not part of the token. ONE scanner (:func:`scan_ref`) implements
# these rules for both submission (:func:`find_refs`) and completion (:func:`ref_at`).
_UNQUOTED_CHARS = r"[\w./#-]"
_TOKEN_CHAR = re.compile(_UNQUOTED_CHARS)
_WORD_CHAR = re.compile(r"\w")
_QUOTED_END = re.compile(r"$|[\s,;:!?.)\]]|'s\b")

TIER0_SHARE = 0.15
TIER2_SHARE = 0.5
MIN_SECTION_TOKENS = 24
FTS_CANDIDATES = 48
RECENT_CANDIDATES = 16  # most recently modified matching sections added before the BM25 cutoff
LINK_ANCHORS = 4
LINK_CANDIDATES = 12
TAG_CANDIDATES = 8


@dataclass(slots=True)
class PackItem:
    tier: int
    path: str
    title: str
    heading: str
    tokens: int
    truncated: bool = False

    @property
    def label(self) -> str:
        return f"{self.title} › {self.heading}" if self.heading and self.heading != self.title else self.title


@dataclass(slots=True)
class ContextPack:
    text: str = ""
    tokens: int = 0
    budget: int = 0
    items: list[PackItem] = field(default_factory=list)
    raw_tokens: int = 0
    query: str = ""

    @property
    def saved_tokens(self) -> int:
        return max(0, self.raw_tokens - self.tokens)

    @property
    def pct_saved(self) -> float:
        return 0.0 if self.raw_tokens <= 0 else 100.0 * self.saved_tokens / self.raw_tokens

    @property
    def empty(self) -> bool:
        return not self.text


@dataclass(frozen=True, slots=True)
class RefToken:
    """One ``@ref`` occurrence: ``[start, end)`` span in the text and the parsed reference."""

    start: int
    end: int
    ref: str
    quoted: bool


def scan_ref(text: str, at: int, *, partial: bool = False) -> tuple[RefToken, int] | None:
    """Scan the ``@ref`` token whose ``@`` sits at ``text[at]``.

    Returns ``(token, consumed_end)`` — ``token.end`` excludes trailing sentence
    periods, ``consumed_end`` includes them — or ``None``. With ``partial`` (the
    completion path) an unterminated ``@"quoted`` fragment and a bare ``@`` are
    accepted too; every other rule is identical for submission and completion.
    """
    if at < 0 or at >= len(text) or text[at] != "@":
        return None
    if at > 0 and (_WORD_CHAR.match(text[at - 1]) or text[at - 1] in '@"'):
        return None
    if text[at + 1: at + 2] == '"':
        line_end = text.find("\n", at + 2)
        line_end = len(text) if line_end == -1 else line_end
        close = text.find('"', at + 2, line_end)
        if close == -1:
            if not partial:
                return None
            return RefToken(at, line_end, text[at + 2: line_end], True), line_end
        if not _QUOTED_END.match(text, close + 1):
            return None
        ref = text[at + 2: close].strip()
        if not ref and not partial:
            return None
        return RefToken(at, close + 1, ref, True), close + 1
    end = at + 1
    if end < len(text) and _WORD_CHAR.match(text[end]):
        while end < len(text) and _TOKEN_CHAR.match(text[end]):
            end += 1
    raw = text[at + 1: end]
    ref = raw.rstrip(".")
    if not ref:
        return (RefToken(at, at + 1, "", False), at + 1) if partial and not raw else None
    return RefToken(at, at + 1 + len(ref), ref, False), end


def find_refs(text: str) -> list[RefToken]:
    """Find every complete ``@ref`` token (submission / pin extraction)."""
    out: list[RefToken] = []
    pos = 0
    while (at := text.find("@", pos)) != -1:
        found = scan_ref(text, at)
        if found is None:
            pos = at + 1
            continue
        token, consumed = found
        out.append(token)
        pos = max(consumed, at + 1)
    return out


def ref_at(line: str, column: int) -> RefToken | None:
    """The full (possibly incomplete) ``@ref`` token touching ``column`` in ``line``.

    Uses :func:`scan_ref`, so the reference handed to completion is exactly
    what submission would pin (``@roadmap.`` → ``roadmap``), and the
    replacement span always covers the whole token.
    """
    column = max(0, min(column, len(line)))
    at = line.rfind("@", 0, column)
    while at != -1:
        found = scan_ref(line, at, partial=True)
        if found is None:
            at = line.rfind("@", 0, at)
            continue
        token, consumed = found
        if column > consumed or column <= token.start:
            return None
        return token
    return None


def parse_pins(text: str) -> list[str]:
    """Extract ``@note`` / ``@note#heading`` / ``@"long name"`` references from a prompt."""
    pins: dict[str, None] = {}
    for token in find_refs(text):
        pins.setdefault(token.ref, None)
    return list(pins)


def split_ref(ref: str) -> tuple[str, str | None]:
    name, _, heading = ref.partition("#")
    return name.strip(), (heading.strip() or None)


class Retriever:
    """Builds least-token Context Packs from the FTS5 index."""

    def __init__(self, indexer: Indexer, vault: Vault, telemetry: TokenTelemetry | None = None) -> None:
        self.indexer = indexer
        self.vault = vault
        self.telemetry = telemetry or TokenTelemetry()

    def build(
        self,
        query: str,
        budget: int,
        pins: Sequence[str] = (),
        *,
        project: str = "",
        history_tokens: int = 0,
        record: bool = True,
        now: float | None = None,
    ) -> ContextPack:
        now = time.time() if now is None else now
        pack = ContextPack(budget=budget, query=query)
        pack.raw_tokens = self.indexer.total_tokens() + max(0, history_tokens)
        if budget <= 0:
            return pack

        blocks: list[str] = []
        used = 0
        included: set[tuple[str, str]] = set()

        # --- Tier 2: pinned (highest intent, capped at TIER2_SHARE)
        pinned_paths: list[str] = []
        tier2_cap = int(budget * TIER2_SHARE) if pins else 0
        tier2_used = 0
        for ref in pins:
            name, heading = split_ref(ref)
            path = self.indexer.resolve_note(name)
            if path is None:
                continue
            pinned_paths.append(path)
            for sec in self.indexer.note_sections(path, heading):
                if not sec.body or sec.key in included:
                    continue
                remaining = tier2_cap - tier2_used
                block, cost, truncated = _section_block(sec, remaining, tier=2)
                if not block:
                    break
                tier2_used += cost + bool(blocks)
                blocks.append(block)
                included.add(sec.key)
                pack.items.append(PackItem(2, sec.path, sec.title, sec.heading, cost, truncated))
        used += tier2_used

        # --- Candidates for tiers 0/1: FTS + tag matches + resolved 1-hop wikilink neighbours,
        # all gathered *before* ranking so link/tag/recency signals can promote them.
        hits, linked = self._candidates(query, pinned_paths)
        ranked = self._rank(hits, query, linked, now)

        # --- Tier 0: index header
        tier0_cap = max(0, int(budget * TIER0_SHARE))
        header_lines: list[str] = []
        summary = self.vault.project_summary(project) if project else ""
        if summary:
            header_lines.append(sanitize_data(f"Project {project}: {summary}"))
        seen_notes: dict[str, SectionHit] = {}
        for hit in ranked:
            seen_notes.setdefault(hit.path, hit)
        for hit in list(seen_notes.values())[:5]:
            line = f"- {hit.title}" + (f": {hit.summary}" if hit.summary else "")
            header_lines.append(sanitize_data(line[:140]))
        if header_lines:
            header = "## Memory index\n" + "\n".join(header_lines)
            header = truncate_to_tokens(header, tier0_cap)
            if header:
                cost = estimate_tokens(header)
                used += cost + bool(blocks)
                blocks.insert(0, header)
                pack.items.insert(0, PackItem(0, "", "index", "", cost))

        # --- Tier 1: ranked sections fill the rest
        for hit in ranked:
            if hit.key in included or not hit.body:
                continue
            remaining = budget - used - bool(blocks)
            if remaining < MIN_SECTION_TOKENS:
                break
            block, cost, truncated = _section_block(hit, remaining, tier=1)
            if not block:
                continue
            used += cost + bool(blocks)
            blocks.append(block)
            included.add(hit.key)
            pack.items.append(PackItem(1, hit.path, hit.title, hit.heading, cost, truncated))

        # Blocks are sanitised before they are costed; sanitising again is a no-op
        # (idempotent), so the prompt-side wrapper can never push the pack past budget.
        text = truncate_to_tokens(sanitize_data("\n\n".join(blocks)), budget)
        pack.text = text
        pack.tokens = estimate_tokens(text)
        if record:
            self.telemetry.record(pack.raw_tokens, pack.tokens)
        return pack

    def _candidates(self, query: str, pinned_paths: list[str]) -> tuple[list[SectionHit], set[str]]:
        """Gather FTS hits plus tag matches and resolved 1-hop wikilink neighbours of the anchors."""
        terms = query_terms(query)
        if not terms and not pinned_paths:
            return [], set()
        hits = self.indexer.search(query, limit=FTS_CANDIDATES, recent=RECENT_CANDIDATES) if terms else []
        for hit in hits:
            hit.data_source = "fts"
        have = {h.key for h in hits}
        have_notes = {h.path for h in hits}

        def add(path: str, source: str) -> None:
            if path in have_notes or path in pinned_paths:
                return
            have_notes.add(path)
            for sec in self.indexer.best_sections(path, query, limit=2):
                if sec.key not in have:
                    sec.data_source = source
                    hits.append(sec)
                    have.add(sec.key)

        for path in self.indexer.tagged_notes(terms, limit=TAG_CANDIDATES) if terms else []:
            add(path, "tag")
        anchors: dict[str, SectionHit | None] = {}
        for h in hits:
            if h.data_source == "fts" and len(anchors) < LINK_ANCHORS:
                anchors.setdefault(h.path, h)
        for path in pinned_paths:
            anchors.setdefault(path, None)
        links: list[str] = []
        for path, hit in anchors.items():
            meta = hit or self.indexer.note_meta(path)
            if meta:
                links.extend(meta.links)
        linked = self.indexer.resolve_links(links)
        for path in linked[:LINK_CANDIDATES]:
            add(path, "link")
        return hits, set(linked)

    def _rank(self, hits: list[SectionHit], query: str, linked_paths: set[str], now: float) -> list[SectionHit]:
        if not hits:
            return []
        terms = set(query_terms(query))
        fts_scores = [h.score for h in hits if h.data_source == "fts"] or [0.0]
        hi, lo = max(fts_scores), min(fts_scores)
        span = (hi - lo) or 1.0

        def score(h: SectionHit) -> float:
            base = (h.score - lo) / span if h.data_source == "fts" else 0.0  # 0..1
            tag_boost = 0.35 * len(terms & {t.lower() for t in h.tags})
            link_boost = 0.4 if h.path in linked_paths else 0.0
            age_days = max(0.0, (now - h.mtime) / 86400.0)
            recency = 0.25 / (1.0 + age_days / 14.0)
            memory_boost = 0.1 if h.path.startswith("_ai-memory/") else 0.0
            return base + tag_boost + link_boost + recency + memory_boost

        return sorted(hits, key=lambda h: (-score(h), h.path, h.heading))


def _section_block(sec: SectionHit, remaining: int, tier: int) -> tuple[str, int, bool]:
    """Render a section as a pack block, costing the *sanitised* text the prompt will carry."""
    header = sanitize_data(
        f"### {sec.title}" + (f" › {sec.heading}" if sec.heading and sec.heading != sec.title else "")
    )
    header_cost = estimate_tokens(header) + 1
    if remaining - header_cost < MIN_SECTION_TOKENS // 2:
        return "", 0, False
    clean = sanitize_data(sec.body)
    body = truncate_to_tokens(clean, remaining - header_cost)
    if not body:
        return "", 0, False
    block = f"{header}\n{body}"
    while estimate_tokens(block) > remaining and body:
        body = truncate_to_tokens(body, max(1, estimate_tokens(body) - 8))
        block = f"{header}\n{body}"
    if estimate_tokens(block) > remaining:
        return "", 0, False
    return block, estimate_tokens(block), body != clean


# ---------------------------------------------------------------------- handoff
_DECISION_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:decision|decided|we will|chose|choose)\b[:\s](.+)$", re.IGNORECASE)
_FILE_RE = re.compile(r"(?<![\w/])((?:[\w.-]+/)*[\w-]+\.(?:py|ts|tsx|js|jsx|md|json|toml|yaml|yml|css|tcss|html|rs|go|gd|sh|swift))\b")


def history_tokens(messages: Sequence[ChatMessage]) -> int:
    return sum(estimate_tokens(m.content) for m in messages)


def distill_handoff(session: SessionState, budget: int = 350) -> str:
    """Deterministically compress a session into a compact cross-AI handoff note."""
    msgs = session.messages
    users = [m for m in msgs if m.role == "user"]
    answers = [m for m in msgs if m.role == "assistant"]
    decisions: list[str] = []
    files: dict[str, None] = {}
    tasks: list[str] = []
    for m in msgs:
        for line in m.content.splitlines():
            dm = _DECISION_RE.match(line)
            if dm:
                decisions.append(dm.group(1).strip()[:120])
        for fm in _FILE_RE.finditer(m.content):
            files.setdefault(fm.group(1), None)
        for t in m.tasks:
            tasks.append(f"{t.id} [{t.status}] {t.agent.info.short}: {t.prompt[:70]}")
            for f in t.files:
                files.setdefault(f, None)

    parts = [f"# Handoff · {session.title}"]
    if session.last_thinker:
        parts.append(f"Previous thinker: {session.last_thinker.display}. Mode: {session.mode}.")
    if users:
        parts.append(f"Goal: {_one_line(users[0].content, 200)}")
        if len(users) > 1:
            parts.append(f"Latest ask: {_one_line(users[-1].content, 200)}")
    if answers:
        parts.append(f"Last answer: {_one_line(answers[-1].content, 360)}")
    if decisions:
        parts.append("Decisions:\n" + "\n".join(f"- {d}" for d in decisions[-5:]))
    if files:
        parts.append("Files: " + ", ".join(list(files)[-10:]))
    if tasks:
        parts.append("Worker tasks:\n" + "\n".join(f"- {t}" for t in tasks[-5:]))
    parts.append(f"Turns: {len(users)}")
    # The handoff must be strictly *below* its budget (spec: "<350 tokens").
    return truncate_to_tokens(sanitize_data("\n".join(parts)), max(1, budget - 1))


def _one_line(text: str, limit: int) -> str:
    flat = re.sub(r"```.*?```", "[code]", text, flags=re.DOTALL)
    flat = " ".join(flat.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
