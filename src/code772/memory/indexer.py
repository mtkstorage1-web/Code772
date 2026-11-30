"""Incremental SQLite FTS5 index of vault notes, sliced by heading.

The database lives **outside** the vault (default ``~/.local/share/code772/index.sqlite``)
so iCloud / Obsidian Sync never touch SQLite files.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from code772.config import path_inside as config_path_inside
from code772.memory.vault import Vault, parse_frontmatter
from code772.tokens import estimate_tokens

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|[^\]]*)?\]\]")
_TAG_RE = re.compile(r"(?<![\w/#&])#([A-Za-z][\w/-]*)")
_EMBED_RE = re.compile(r"!\[\[[^\]]*\]\]|!\[[^\]]*\]\([^)]*\)")
_COMMENT_RE = re.compile(r"<!--.*?-->|%%.*?%%", re.DOTALL)
_QUERY_WORD_RE = re.compile(r"[\w]+", re.UNICODE)
_STOPWORDS = frozenset(
    "a an and are as at be but by can do for from has have how i if in is it its me my of on or "
    "please so that the their then there this to us was we what when where which who why will "
    "with you your".split()
)


@dataclass(slots=True)
class Section:
    heading: str
    level: int
    body: str
    ordinal: int = 0


@dataclass(slots=True)
class SectionHit:
    path: str
    title: str
    heading: str
    body: str
    score: float
    tokens: int
    mtime: float
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    summary: str = ""
    data_source: str = "fts"  # how the candidate was found: fts | tag | link | pin

    @property
    def key(self) -> tuple[str, str]:
        return (self.path, self.heading)


@dataclass(slots=True)
class IndexStats:
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    denied: int = 0  # cached notes purged because they (or their folder) became unreadable
    errors: int = 0
    partial: bool = False  # some folders could not be scanned
    denied_dirs: list[str] = field(default_factory=list)  # vault-relative folders the scan could not read
    total_notes: int = 0
    total_tokens: int = 0
    seconds: float = 0.0


@dataclass(slots=True)
class NoteCatalog:
    """In-memory snapshot of note paths, names, titles and headings.

    Built off the event loop after each index refresh so ``@note`` completion
    (which runs on every keystroke) never touches SQLite. Resolution mirrors
    :meth:`Indexer.resolve_note`.
    """

    notes: list[tuple[str, str, str, float]] = field(default_factory=list)  # (path, name, title, mtime)
    heading_map: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.notes.sort(key=lambda n: (-n[3], n[0]))

    def matches(self, prefix: str = "", limit: int = 8) -> list[str]:
        """Paths whose filename, title or vault-relative path starts with ``prefix`` (newest first)."""
        want = prefix.casefold()
        out: list[str] = []
        for path, name, title, _ in self.notes:
            if name.casefold().startswith(want) or title.casefold().startswith(want) or path.casefold().startswith(want):
                out.append(path)
                if len(out) >= limit:
                    break
        return out

    def resolve(self, name: str) -> str | None:
        name = name.strip().removesuffix(".md").strip("/")
        if not name:
            return None
        paths = {n[0] for n in self.notes}
        for candidate in (name, name + ".md"):
            if candidate in paths:
                return candidate
        folded = name.casefold()
        by_length = sorted(self.notes, key=lambda n: (len(n[0]), n[0]))
        if "/" in name:
            for path, _, _, _ in by_length:
                low = path.casefold()
                if low == folded + ".md" or low.endswith("/" + folded + ".md"):
                    return path
            # Title fallback only for notes that live in the link's own folder.
            return next((n[0] for n in by_length if _title_in_folder(n[0], n[2], name)), None)
        leaf = folded.split("/")[-1]
        return next((n[0] for n in by_length if n[1].casefold() == leaf or n[2].casefold() == folded), None)

    def headings(self, path: str) -> list[str]:
        return list(self.heading_map.get(path, []))


def strip_boilerplate(text: str) -> str:
    """Remove comments, embeds, horizontal rules and collapse blank lines."""
    text = _COMMENT_RE.sub("", text)
    text = _EMBED_RE.sub("", text)
    lines = []
    blank = False
    for line in text.splitlines():
        stripped = line.rstrip()
        if stripped.strip() in ("---", "***", "___"):
            continue
        if not stripped.strip():
            if blank:
                continue
            blank = True
            lines.append("")
            continue
        blank = False
        lines.append(stripped)
    return "\n".join(lines).strip()


def slice_sections(body: str, title: str) -> list[Section]:
    """Split markdown into heading sections (ignoring headings inside code fences)."""
    sections: list[Section] = []
    heading, level = title, 0
    buf: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            buf.append(line)
            continue
        match = None if in_fence else _HEADING_RE.match(line)
        if match:
            content = strip_boilerplate("\n".join(buf))
            if content or level > 0:
                sections.append(Section(heading=heading, level=level, body=content))
            heading, level, buf = match.group(2).strip(), len(match.group(1)), []
        else:
            buf.append(line)
    content = strip_boilerplate("\n".join(buf))
    if content or level > 0 or not sections:
        sections.append(Section(heading=heading, level=level, body=content))
    for i, sec in enumerate(sections):
        sec.ordinal = i
    return sections


def extract_links(text: str) -> list[str]:
    """Wikilink targets, keeping the full link path (``folder/Note``) to tell same-named notes apart."""
    seen: dict[str, None] = {}
    for m in _WIKILINK_RE.finditer(text):
        target = m.group(1).strip().removesuffix(".md").strip("/")
        if target:
            seen.setdefault(target, None)
    return list(seen)


def vault_db_path(base: Path | str, vault: Vault) -> Path:
    """Per-vault database file derived from ``base`` and the canonical vault path."""
    base = Path(base).expanduser()
    digest = hashlib.sha256(str(vault.root).encode("utf-8")).hexdigest()[:16]
    suffix = base.suffix or ".sqlite"
    return base.with_name(f"{base.stem}-{digest}{suffix}")


def extract_tags(text: str, meta: dict | None = None) -> list[str]:
    tags: dict[str, None] = {}
    raw = (meta or {}).get("tags")
    if isinstance(raw, str):
        raw = [t for t in re.split(r"[,\s]+", raw) if t]
    if isinstance(raw, list):
        for t in raw:
            if t is not None:
                tags.setdefault(str(t).lstrip("#").lower(), None)
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or _HEADING_RE.match(line):
            continue
        for m in _TAG_RE.finditer(line):
            tags.setdefault(m.group(1).lower(), None)
    return list(tags)


def query_terms(query: str) -> list[str]:
    terms: dict[str, None] = {}
    for word in _QUERY_WORD_RE.findall(query.lower()):
        if len(word) < 2 or word in _STOPWORDS:
            continue
        terms.setdefault(word, None)
    return list(terms)[:24]


def fts_query(query: str) -> str:
    terms = query_terms(query)
    return " OR ".join(f'"{t}"*' for t in terms)


class Indexer:
    """Heading-sliced FTS5 index with tag & wikilink metadata."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS notes (
        path TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        title TEXT NOT NULL,
        mtime REAL NOT NULL,
        tags TEXT NOT NULL DEFAULT '',
        links TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '',
        tokens INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS notes_name ON notes(name COLLATE NOCASE);
    CREATE TABLE IF NOT EXISTS sections (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL,
        heading TEXT NOT NULL,
        level INTEGER NOT NULL,
        ordinal INTEGER NOT NULL,
        body TEXT NOT NULL,
        tokens INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sections_path ON sections(path);
    CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
        title, heading, body, tags, tokenize = 'porter unicode61'
    );
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
    """

    def __init__(self, db_path: Path | str, vault: Vault, *, per_vault: bool = True) -> None:
        """Open (or create) the index for ``vault``.

        With ``per_vault`` (default) ``db_path`` is a base name and the actual
        file is keyed by a hash of the canonical vault path, so two cockpits on
        different vaults can never share rows. Every connection re-verifies the
        stored vault identity before use.
        """
        self.vault = vault
        self.vault_key = str(vault.root)
        self.db_path = vault_db_path(db_path, vault) if per_vault else Path(db_path).expanduser()
        if self._inside_vault(self.db_path, vault.path):
            raise ValueError(f"index must live outside the vault (got {self.db_path})")
        self._lock = threading.RLock()
        self.refreshing = False
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(verify=False) as conn:
            conn.executescript(self.SCHEMA)
            stored = conn.execute("SELECT value FROM meta WHERE key='vault'").fetchone()
            if stored and stored[0] != self.vault_key:
                self._clear(conn)
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('vault', ?)", (self.vault_key,))

    @staticmethod
    def _inside_vault(db: Path, vault: Path) -> bool:
        return path_inside(db, vault)

    @contextlib.contextmanager
    def _connect(self, *, verify: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                with conn:
                    if verify:
                        row = conn.execute("SELECT value FROM meta WHERE key='vault'").fetchone()
                        if not row or row[0] != self.vault_key:
                            raise sqlite3.DatabaseError(
                                f"index {self.db_path} belongs to another vault; refusing to query it"
                            )
                    yield conn
            finally:
                conn.close()

    @staticmethod
    def _clear(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM notes")
        conn.execute("DELETE FROM sections")
        conn.execute("DELETE FROM sections_fts")

    # ------------------------------------------------------------------ indexing
    def refresh(self) -> IndexStats:
        """Incrementally (re)index changed notes based on mtime."""
        """Incrementally (re)index changed notes based on mtime.

        Inaccessible content is never left searchable: notes that can no longer
        be read, and cached notes under folders the scan was denied, are purged
        (counted as ``denied``, not ``removed``) and the stats flag a partial scan.
        """
        started = time.perf_counter()
        stats = IndexStats()
        self.refreshing = True
        try:
            with self._connect() as conn:
                known = {row[0]: row[1] for row in conn.execute("SELECT path, mtime FROM notes")}
                seen: set[str] = set()
                for note in self.vault.iter_notes():
                    rel = self.vault.rel(note)
                    seen.add(rel)
                    try:
                        mtime = note.stat().st_mtime
                    except OSError:
                        # Unreadable, vanished or otherwise failing: cached text must not stay
                        # searchable (purged rows count as denied; unknown notes as errors).
                        self._purge(conn, rel, known, stats)
                        continue
                    if rel in known and abs(known[rel] - mtime) < 1e-6:
                        if self.vault.read_access(note) != "ok":
                            self._purge(conn, rel, known, stats)
                        else:
                            stats.unchanged += 1
                        continue
                    text = self.vault.read_text(note)
                    if text is None:
                        self._purge(conn, rel, known, stats)
                        continue
                    self._index_note(conn, rel, note.stem, mtime, text)
                    stats.indexed += 1
                denied_dirs = list(self.vault.scan_denied)
                stats.denied_dirs = denied_dirs
                stats.partial = bool(denied_dirs or self.vault.scan_errors)
                for rel in set(known) - seen:
                    self._delete(conn, rel)
                    if _under_any(rel, denied_dirs):
                        stats.denied += 1
                    else:
                        stats.removed += 1
                row = conn.execute("SELECT COUNT(*), COALESCE(SUM(tokens), 0) FROM notes").fetchone()
                stats.total_notes, stats.total_tokens = int(row[0]), int(row[1])
        finally:
            self.refreshing = False
        stats.seconds = time.perf_counter() - started
        return stats

    def _purge(self, conn: sqlite3.Connection, rel: str, known: dict[str, float], stats: IndexStats) -> None:
        if rel in known:
            self._delete(conn, rel)
            stats.denied += 1
        else:
            stats.errors += 1

    def _delete(self, conn: sqlite3.Connection, rel: str) -> None:
        ids = [r[0] for r in conn.execute("SELECT id FROM sections WHERE path=?", (rel,))]
        conn.executemany("DELETE FROM sections_fts WHERE rowid=?", [(i,) for i in ids])
        conn.execute("DELETE FROM sections WHERE path=?", (rel,))
        conn.execute("DELETE FROM notes WHERE path=?", (rel,))

    def _index_note(self, conn: sqlite3.Connection, rel: str, name: str, mtime: float, text: str) -> None:
        self._delete(conn, rel)
        meta, body = parse_frontmatter(text)
        title = str(meta.get("title") or name)
        tags = extract_tags(body, meta)
        links = extract_links(body)
        sections = slice_sections(body, title)
        summary = str(meta.get("summary") or "")
        if not summary:
            for sec in sections:
                first = next((ln.strip() for ln in sec.body.splitlines() if ln.strip()), "")
                if first:
                    summary = first[:160]
                    break
        conn.execute(
            "INSERT INTO notes(path, name, title, mtime, tags, links, summary, tokens) VALUES (?,?,?,?,?,?,?,?)",
            (rel, name, title, mtime, " ".join(tags), "\n".join(links), summary, estimate_tokens(text)),
        )
        tag_text = " ".join(tags)
        for sec in sections:
            if not sec.body and sec.level == 0:
                continue
            cur = conn.execute(
                "INSERT INTO sections(path, heading, level, ordinal, body, tokens) VALUES (?,?,?,?,?,?)",
                (rel, sec.heading, sec.level, sec.ordinal, sec.body, estimate_tokens(sec.body)),
            )
            conn.execute(
                "INSERT INTO sections_fts(rowid, title, heading, body, tags) VALUES (?,?,?,?,?)",
                (cur.lastrowid, title, sec.heading, sec.body, tag_text),
            )

    # ------------------------------------------------------------------ queries
    _SEARCH_SQL = """
        SELECT s.path, n.title, s.heading, s.body, bm25(sections_fts, 6.0, 3.0, 1.0, 4.0) AS rank,
               s.tokens, n.mtime, n.tags, n.links, n.summary
        FROM sections_fts JOIN sections s ON s.id = sections_fts.rowid
        JOIN notes n ON n.path = s.path
        WHERE sections_fts MATCH ?
        ORDER BY {order}
        LIMIT ?
    """

    def search(self, query: str, limit: int = 12, *, recent: int = 0) -> list[SectionHit]:
        """BM25-ranked matching sections.

        ``recent`` adds up to that many of the most recently modified *matching*
        sections to the candidate set before the cutoff, so a newer note is not
        excluded just because older notes out-rank it lexically.
        """
        match = fts_query(query)
        if not match:
            return []
        try:
            with self._connect() as conn:
                rows = conn.execute(self._SEARCH_SQL.format(order="rank, s.path, s.ordinal"), (match, limit)).fetchall()
                if recent > 0:
                    rows += conn.execute(
                        self._SEARCH_SQL.format(order="n.mtime DESC, rank, s.path, s.ordinal"), (match, recent)
                    ).fetchall()
        except sqlite3.Error:
            return []
        hits: dict[tuple[str, str], SectionHit] = {}
        for r in rows:
            hit = self._hit(r, score=-float(r[4]))
            hits.setdefault(hit.key, hit)
        return list(hits.values())

    @staticmethod
    def _hit(r: tuple, score: float) -> SectionHit:
        return SectionHit(
            path=r[0], title=r[1], heading=r[2], body=r[3], score=score, tokens=int(r[5]), mtime=float(r[6]),
            tags=[t for t in str(r[7]).split() if t], links=[ln for ln in str(r[8]).split("\n") if ln],
            summary=str(r[9]),
        )

    def resolve_note(self, name: str) -> str | None:
        """Resolve an Obsidian note name, link path (``folder/Note``) or relative path."""
        name = name.strip().removesuffix(".md").strip("/")
        if not name:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT path FROM notes WHERE path = ? OR path = ?", (name, name + ".md")).fetchone()
            if row:
                return row[0]
            if "/" in name:
                # Folder-qualified link: only a note at exactly that (partial) path may match.
                # Never fall back to a same-named note in another folder.
                row = conn.execute(
                    "SELECT path FROM notes WHERE path = ? COLLATE NOCASE OR path LIKE ? ESCAPE '\\' COLLATE NOCASE "
                    "ORDER BY length(path), path LIMIT 1",
                    (name + ".md", "%/" + _like_escape(name) + ".md"),
                ).fetchone()
                if row:
                    return row[0]
                # Title fallback only for notes inside the link's own folder — never elsewhere.
                rows = conn.execute("SELECT path, title FROM notes ORDER BY length(path), path").fetchall()
                return next((r[0] for r in rows if _title_in_folder(r[0], r[1], name)), None)
            row = conn.execute(
                "SELECT path FROM notes WHERE name = ? COLLATE NOCASE OR title = ? COLLATE NOCASE "
                "ORDER BY length(path), path LIMIT 1",
                (name.split("/")[-1], name),
            ).fetchone()
        return row[0] if row else None

    def resolve_links(self, links: list[str]) -> list[str]:
        out: dict[str, None] = {}
        for link in links:
            path = self.resolve_note(link)
            if path:
                out.setdefault(path, None)
        return list(out)

    def best_sections(self, path: str, query: str, limit: int = 2) -> list[SectionHit]:
        """Best-matching sections of one note (FTS rank when the query matches, else document order)."""
        match = fts_query(query)
        rows: list[tuple] = []
        if match:
            sql = """
                SELECT s.path, n.title, s.heading, s.body, bm25(sections_fts, 6.0, 3.0, 1.0, 4.0) AS rank,
                       s.tokens, n.mtime, n.tags, n.links, n.summary
                FROM sections_fts JOIN sections s ON s.id = sections_fts.rowid
                JOIN notes n ON n.path = s.path
                WHERE sections_fts MATCH ? AND s.path = ?
                ORDER BY rank, s.ordinal LIMIT ?
            """
            with contextlib.suppress(sqlite3.Error), self._connect() as conn:
                rows = conn.execute(sql, (match, path, limit)).fetchall()
        hits = [self._hit(r, score=-float(r[4])) for r in rows]
        if not hits:
            hits = [h for h in self.note_sections(path) if h.body][:limit]
        return hits

    def tagged_notes(self, tags: list[str], limit: int = 12) -> list[str]:
        """Paths of notes carrying any of ``tags`` (most recent first)."""
        tags = [t.lower() for t in tags if t]
        if not tags:
            return []
        clauses = " OR ".join("(' ' || tags || ' ') LIKE ? ESCAPE '\\'" for _ in tags)
        params: list[object] = [f"% {_like_escape(t)} %" for t in tags]
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT path FROM notes WHERE {clauses} ORDER BY mtime DESC LIMIT ?", (*params, limit)
            ).fetchall()
        return [r[0] for r in rows]

    def note_sections(self, path: str, heading: str | None = None) -> list[SectionHit]:
        sql = """
            SELECT s.path, n.title, s.heading, s.body, 0, s.tokens, n.mtime, n.tags, n.links, n.summary
            FROM sections s JOIN notes n ON n.path = s.path WHERE s.path = ?
        """
        params: list[object] = [path]
        if heading:
            sql += " AND s.heading = ? COLLATE NOCASE"
            params.append(heading)
        sql += " ORDER BY s.ordinal"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hit(r, score=0.0) for r in rows]

    def note_meta(self, path: str) -> SectionHit | None:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT path, title, '', '', 0, tokens, mtime, tags, links, summary FROM notes WHERE path=?", (path,)
            ).fetchone()
        return self._hit(r, 0.0) if r else None

    def note_names(self, prefix: str = "", limit: int = 20) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM notes WHERE name LIKE ? ESCAPE '\\' ORDER BY mtime DESC LIMIT ?",
                (_like_escape(prefix) + "%", limit),
            ).fetchall()
        return [r[0] for r in rows]

    def note_paths(self, prefix: str = "", limit: int = 20) -> list[str]:
        """Find unique references by filename, title, or vault-relative path."""
        pattern = _like_escape(prefix) + "%"
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT path FROM notes WHERE name LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\' "
                "OR path LIKE ? ESCAPE '\\' ORDER BY mtime DESC, path LIMIT ?",
                (pattern, pattern, pattern, limit),
            ).fetchall()
        return [row[0] for row in rows]

    def headings(self, path: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT heading FROM sections WHERE path=? ORDER BY ordinal", (path,)).fetchall()
        return [r[0] for r in rows]

    def catalog(self) -> NoteCatalog:
        """Snapshot every note's path/name/title/mtime and headings (blocking; call off the UI loop)."""
        with self._connect() as conn:
            notes = [(r[0], r[1], r[2], float(r[3]))
                     for r in conn.execute("SELECT path, name, title, mtime FROM notes")]
            heading_map: dict[str, list[str]] = {}
            for path, heading in conn.execute("SELECT path, heading FROM sections ORDER BY path, ordinal"):
                heading_map.setdefault(path, []).append(heading)
        return NoteCatalog(notes, heading_map)

    def total_tokens(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(SUM(tokens), 0) FROM notes").fetchone()
        return int(row[0])

    def note_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0])


def path_inside(path: Path | str, root: Path | str) -> bool:
    """True when ``path`` canonically resolves inside ``root`` (symlinks resolved, case-normalized)."""
    return config_path_inside(path, root)


def _title_in_folder(path: str, title: str, link: str) -> bool:
    """True when ``path`` lies directly in the folder named by the folder-qualified ``link``
    and its frontmatter title matches the link's leaf (or the whole link)."""
    folder, _, leaf = link.casefold().rpartition("/")
    parent = path.casefold().rpartition("/")[0]
    if not folder or not (parent == folder or parent.endswith("/" + folder)):
        return False
    return title.casefold() in (leaf, link.casefold())


def _under_any(rel: str, dirs: list[str]) -> bool:
    return any(d == "." or rel == d or rel.startswith(d.rstrip("/") + "/") for d in dirs)


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
