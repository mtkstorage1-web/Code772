"""Obsidian vault access: ``_ai-memory/`` init, frontmatter, MOC updater, TCC-safe IO.

All writes are confined to ``<vault>/_ai-memory/``; everything else in the
vault is strictly read-only.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import errno
import os
import re
import secrets
import stat as _stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

import yaml

AI_MEMORY = "_ai-memory"
INDEX_NOTE = "00-INDEX.md"
FOLDERS: dict[str, str] = {
    "identity": "05-Identity",
    "project": "10-Projects",
    "skill": "15-Skills",
    "decision": "20-Decisions",
    "learning": "25-Learnings",
    "fact": "30-Facts",
    "session": "40-Sessions",
}
FOLDER_TITLES = {
    "05-Identity": "Identity & Rules",
    "10-Projects": "Projects",
    "15-Skills": "Skills & Playbooks",
    "20-Decisions": "Decisions",
    "25-Learnings": "Learnings & Corrections",
    "30-Facts": "Facts & Patterns",
    "40-Sessions": "Sessions",
}
HUB_NAMES = {
    "05-Identity": "Hub - Identity",
    "10-Projects": "Hub - Projects",
    "15-Skills": "Hub - Skills",
    "20-Decisions": "Hub - Decisions",
    "25-Learnings": "Hub - Learnings",
    "30-Facts": "Hub - Facts",
    "40-Sessions": "Hub - Sessions",
}
KIND_PREFIXES = {
    "identity": "Identity - ",
    "skill": "Skill - ",
    "learning": "Learning - ",
}
SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules", ".DS_Store"}
TCC_HINT = (
    "macOS has not granted this terminal access to the vault folder. "
    "Open System Settings → Privacy & Security → Files and Folders (or Full Disk Access), "
    "allow WezTerm, then restart — or switch to a different vault path."
)

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_SLUG_RE = re.compile(r"[^A-Za-z0-9._ -]+")


class VaultWriteError(PermissionError):
    """Raised when a write would land outside ``_ai-memory/``."""


class MemoryExistsError(FileExistsError):
    """Raised when a memory note already exists and ``overwrite`` was not requested."""


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def _is_reparse_point(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & _stat.FILE_ATTRIBUTE_REPARSE_POINT)


def path_kind(path: Path) -> str:
    """Classify ``path`` via ``os.stat`` so TCC denials are never mistaken for absence.

    Returns ``"dir"``, ``"file"``, ``"other"`` or ``"missing"``; raises
    ``PermissionError`` when macOS (or the filesystem) denies access.
    """
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return "missing"
    except NotADirectoryError:
        return "missing"
    if _stat.S_ISDIR(st.st_mode):
        return "dir"
    return "file" if _stat.S_ISREG(st.st_mode) else "other"


def _is_dir(path: Path) -> bool:
    """Like ``Path.is_dir`` but lets ``PermissionError`` (TCC) propagate instead of returning False."""
    try:
        return path_kind(path) == "dir"
    except PermissionError:
        raise
    except OSError:
        return False


@dataclass(slots=True)
class VaultStatus:
    path: Path
    exists: bool = False
    readable: bool = False
    writable: bool = False
    initialized: bool = False
    note_count: int = 0
    message: str = ""
    permission_denied: bool = False
    denied_dirs: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exists and self.readable

    @property
    def label(self) -> str:
        if self.permission_denied:
            return "permission denied"
        if not self.exists:
            return "not found"
        if not self.readable:
            return "unreadable"
        return "connected" if self.initialized else "connected (no _ai-memory)"


@dataclass(slots=True)
class MemoryNote:
    path: Path
    title: str
    summary: str
    tags: list[str] = field(default_factory=list)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split YAML frontmatter from body. Malformed frontmatter yields ``{}``."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1))
    except (yaml.YAMLError, ValueError):  # ValueError: invalid timestamps such as 2026-02-30
        meta = None
    body = text[match.end():]
    return (meta if isinstance(meta, dict) else {}), body


def render_frontmatter(meta: dict[str, Any], body: str) -> str:
    dumped = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, default_flow_style=None).strip()
    return f"---\n{dumped}\n---\n\n{body.strip()}\n"


def slugify(title: str, max_len: int = 80) -> str:
    slug = _SLUG_RE.sub("", title).strip().replace("  ", " ")
    slug = re.sub(r"\s+", " ", slug)
    return (slug[:max_len].strip() or "note").replace("/", "-")


def _now_iso() -> str:
    return _dt.datetime.now().replace(microsecond=0).isoformat()


class Vault:
    """TCC-safe view of an Obsidian vault."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).expanduser().absolute()
        self.scan_denied: list[str] = []   # vault-relative dirs the last scan could not read
        self.scan_errors: list[str] = []   # other per-directory scan failures

    @property
    def root(self) -> Path:
        """Canonical vault root (the configured path may itself be a symlink)."""
        try:
            return self.path.resolve()
        except OSError:
            return self.path

    # ---------------------------------------------------------------- paths
    @property
    def memory_dir(self) -> Path:
        return self.path / AI_MEMORY

    @property
    def index_note(self) -> Path:
        return self.memory_dir / INDEX_NOTE

    def is_memory_path(self, target: Path) -> bool:
        try:
            resolved = target.expanduser().resolve()
            return resolved.is_relative_to(self.root / AI_MEMORY)
        except (OSError, ValueError):
            return False

    def contains(self, target: Path | str) -> bool:
        """True when ``target`` canonically resolves inside the vault."""
        try:
            return Path(target).expanduser().resolve().is_relative_to(self.root)
        except (OSError, ValueError):
            return False

    def _memory_parts(self, target: Path) -> list[str]:
        """Lexically split ``target`` into components below the vault root (``_ai-memory/...``)."""
        target = target if target.is_absolute() else self.memory_dir / target
        normalized = Path(os.path.normpath(target))
        for base in (self.path, self.root):
            try:
                rel = normalized.relative_to(base)
            except ValueError:
                continue
            parts = list(rel.parts)
            if len(parts) >= 2 and parts[0] == AI_MEMORY and all(p not in ("", ".", "..") for p in parts):
                return parts
        raise VaultWriteError(f"refusing to write outside {AI_MEMORY}/: {target}")

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.path).as_posix()
        except ValueError:
            return path.as_posix()

    # ---------------------------------------------------------------- status
    def status(self) -> VaultStatus:
        st = VaultStatus(path=self.path)
        try:
            kind = path_kind(self.path)
            if kind != "dir":
                st.message = f"Vault not found at {self.path}" if kind == "missing" else f"Not a folder: {self.path}"
                return st
            st.exists = True
            with os.scandir(self.path) as entries:
                next(entries, None)
            st.readable = True
            st.initialized = path_kind(self.index_note) == "file"
            st.writable = os.access(self.path, os.W_OK)
            st.note_count = sum(1 for _ in self.iter_notes())
            st.denied_dirs = list(self.scan_denied)
            st.message = f"{st.note_count} notes"
            if self.scan_denied:
                st.message += f" · {len(self.scan_denied)} folder(s) not accessible"
        except PermissionError:
            st.permission_denied = True
            st.readable = False
            st.message = TCC_HINT
        except OSError as exc:
            st.message = f"Vault error: {exc}"
        return st

    # ---------------------------------------------------------------- reads (read-only)
    def iter_notes(self) -> Iterator[Path]:
        """Yield every markdown note, skipping hidden/system folders.

        Directory symlinks are never followed. File symlinks are yielded only
        when they resolve to a regular file inside the vault, so content stored
        outside the vault is never indexed. Directories that cannot be scanned
        are recorded in ``scan_denied`` (permission/TCC) or ``scan_errors``.
        """
        self.scan_denied, self.scan_errors = [], []
        root = self.root
        stack = [self.path]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except PermissionError:
                self.scan_denied.append(self.rel(current) if current != self.path else ".")
                continue
            except FileNotFoundError:
                continue
            except OSError:
                self.scan_errors.append(self.rel(current))
                continue
            for entry in entries:
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                try:
                    if entry.is_symlink():
                        if not entry.name.lower().endswith(".md"):
                            continue
                        target = Path(entry.path).resolve()
                        if target.is_relative_to(root) and path_kind(target) == "file":
                            yield Path(entry.path)
                        continue
                    if os.name == "nt" and _is_reparse_point(os.lstat(entry.path)):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".md"):
                        yield Path(entry.path)
                except OSError:
                    continue

    def read_text(self, path: Path) -> str | None:
        """Read a note (``None`` when unreadable or outside the vault).

        POSIX reads walk directory handles using ``O_NOFOLLOW``. Windows reads
        validate containment and inspect reparse points around the path-based
        open. In-vault file symlinks are followed with a bounded hop count.
        """
        try:
            fd = self._open_note(Path(path))
        except (OSError, VaultWriteError):
            return None
        try:
            with os.fdopen(fd, "rb") as handle:
                data = handle.read()
        except OSError:
            return None
        return data.decode("utf-8", errors="replace")

    def read_access(self, path: Path) -> str:
        """Classify a note read as ``"ok"``, ``"denied"`` or ``"missing"`` (for index hygiene).

        Anything that cannot be opened safely inside the vault (symlink escape,
        swapped folder, non-regular file) counts as ``"missing"``.
        """
        try:
            os.close(self._open_note(Path(path)))
            return "ok"
        except VaultWriteError:  # a PermissionError subclass: boundary refusal, not a TCC denial
            return "missing"
        except PermissionError:
            return "denied"
        except OSError:
            return "missing"

    def _vault_parts(self, target: Path) -> list[str]:
        """Lexical components of ``target`` below the vault root (no ``..`` escapes)."""
        target = target if target.is_absolute() else self.path / target
        normalized = Path(os.path.normpath(target))
        for base in (self.path, self.root):
            try:
                rel = normalized.relative_to(base)
            except ValueError:
                continue
            parts = list(rel.parts)
            if parts and all(p not in ("", ".", "..") for p in parts):
                return parts
        raise VaultWriteError(f"refusing to read outside the vault: {target}")

    def _open_note(self, target: Path, *, hops: int = 8) -> int:
        """Open a note read-only through O_NOFOLLOW directory handles; returns a file descriptor."""
        parts = self._vault_parts(target)
        if os.name == "nt":
            return self._open_windows_note(parts, hops)
        for _ in range(hops + 1):
            dir_fd = self._open_dirs(parts[:-1], create=False)
            try:
                name = parts[-1]
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if _stat.S_ISLNK(st.st_mode):
                    link = os.readlink(name, dir_fd=dir_fd)
                    base = self.path.joinpath(*parts[:-1])
                    parts = self._vault_parts(Path(link) if os.path.isabs(link) else base / link)
                    continue
                if not _stat.S_ISREG(st.st_mode):
                    raise IsADirectoryError(f"not a regular file: {target}")
                fd = os.open(name, _READ_FLAGS, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
            try:
                if not _stat.S_ISREG(os.fstat(fd).st_mode):
                    raise IsADirectoryError(f"not a regular file: {target}")
            except BaseException:
                os.close(fd)
                raise
            return fd
        raise VaultWriteError(f"too many symlink hops: {target}")

    @staticmethod
    def _windows_path(root: Path, parts: list[str]) -> Path:
        for part in parts:
            if (part.rstrip(" .") != part or PureWindowsPath(part).is_reserved()
                    or any(char in '<>:"|?*' or ord(char) < 32 for char in part)):
                raise VaultWriteError(f"invalid Windows vault path component: {part!r}")
        target = root.joinpath(*parts)
        if not target.is_relative_to(root):
            raise VaultWriteError(f"refusing to access outside the vault: {target}")
        return target

    def _windows_dirs(
        self, root: Path, parts: list[str], *, create: bool = False, created: list[Path] | None = None,
    ) -> Path:
        target = self._windows_path(root, parts)
        if path_kind(root) != "dir":
            raise FileNotFoundError(f"vault not found: {self.path}")
        if root.resolve(strict=True) != root:
            raise VaultWriteError(f"vault root changed: {root}")
        current = root
        for part in parts:
            current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                if not create:
                    raise
                if not current.parent.resolve(strict=True).is_relative_to(root):
                    raise VaultWriteError(f"folder escaped the vault: {current.parent}")
                try:
                    current.mkdir()
                except FileExistsError:
                    pass
                else:
                    if created is not None:
                        created.append(self.path / current.relative_to(root))
                info = current.lstat()
            if current.is_symlink() or _is_reparse_point(info) or not _stat.S_ISDIR(info.st_mode):
                raise VaultWriteError(f"refusing to access a symlink, reparse point or non-folder: {current}")
        if not target.resolve(strict=True).is_relative_to(root):
            raise VaultWriteError(f"folder escaped the vault: {target}")
        return target

    def _open_windows_note(self, parts: list[str], hops: int) -> int:
        root = self.root
        for _ in range(hops + 1):
            target = self._windows_path(root, parts)
            self._windows_dirs(root, parts[:-1])
            info = target.lstat()
            if target.is_symlink():
                link = target.readlink()
                parts = self._vault_parts(target.parent / link)
                continue
            if (_is_reparse_point(info) or not _stat.S_ISREG(info.st_mode)
                    or not target.resolve(strict=True).is_relative_to(root)):
                raise VaultWriteError(f"refusing to read unsafe note: {target}")
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            try:
                opened = os.fstat(fd)
                if (not _stat.S_ISREG(opened.st_mode)
                        or (opened.st_ino and info.st_ino and not os.path.samestat(opened, info))
                        or target.is_symlink() or not target.resolve(strict=True).is_relative_to(root)):
                    raise VaultWriteError(f"note changed while opening: {target}")
                self._windows_dirs(root, parts[:-1])
            except BaseException:
                os.close(fd)
                raise
            return fd
        raise VaultWriteError(f"too many symlink hops: {root.joinpath(*parts)}")

    def _write_windows_note(self, parts: list[str], content: str, overwrite: bool) -> None:
        root = self.root
        target = self._windows_path(root, parts)
        parent = self._windows_dirs(root, parts[:-1], create=True)
        try:
            existing = target.lstat()
        except FileNotFoundError:
            pass
        else:
            if _stat.S_ISDIR(existing.st_mode):
                raise VaultWriteError(f"refusing to replace a folder: {target}")
            if not overwrite:
                raise MemoryExistsError(f"memory note already exists: {self.rel(target)}")
        temp = parent / f".code772-{secrets.token_hex(6)}.tmp"
        handle = temp.open("x", encoding="utf-8", newline="\n")
        try:
            with handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            self._windows_dirs(root, parts[:-1])
            if overwrite:
                # Replaces a file symlink in place without following its target.
                os.replace(temp, target)
            else:
                # Windows rename is atomic and fails if the destination exists.
                try:
                    os.rename(temp, target)
                except FileExistsError as exc:
                    raise MemoryExistsError(f"memory note already exists: {self.rel(target)}") from exc
        finally:
            with contextlib.suppress(OSError):
                self._windows_dirs(root, parts[:-1])
                temp.unlink()

    # ---------------------------------------------------------------- writes (_ai-memory only)
    def _open_root(self) -> int:
        kind = path_kind(self.path)
        if kind != "dir":
            raise FileNotFoundError(f"vault not found: {self.path}")
        # The configured root may be a symlink (e.g. into iCloud); open its canonical target.
        return os.open(self.root, _DIR_FLAGS)

    def _open_dirs(self, parts: list[str], *, create: bool, created: list[Path] | None = None) -> int:
        """Walk ``parts`` below the vault root with O_NOFOLLOW directory handles.

        Every component is opened relative to its already-validated parent, so a
        directory swapped for a symlink mid-write fails closed (ELOOP/ENOTDIR).
        """
        fd = self._open_root()
        try:
            current = self.path
            for part in parts:
                current = current / part
                try:
                    child = os.open(part, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                        if created is not None:
                            created.append(current)
                    except FileExistsError:
                        pass
                    child = os.open(part, _DIR_FLAGS, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
                        raise VaultWriteError(f"refusing to write through a symlink or non-folder: {current}") from exc
                    raise
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    def exists_in_memory(self, target: Path) -> bool:
        parts = self._memory_parts(target)
        if os.name == "nt":
            try:
                root = self.root
                target = self._windows_path(root, parts)
                self._windows_dirs(root, parts[:-1])
                target.lstat()
                return True
            except (FileNotFoundError, VaultWriteError):
                return False
        try:
            fd = self._open_dirs(parts[:-1], create=False)
        except (FileNotFoundError, VaultWriteError):
            return False
        try:
            os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False
        finally:
            os.close(fd)

    def safe_write(self, target: Path, content: str, *, overwrite: bool = True) -> Path:
        """Atomically write ``content`` to a file inside ``_ai-memory/``.

        POSIX uses anchored directory descriptors. Windows validates the path
        and checks directory components for reparse points. Both publish from
        an exclusively created temporary file in the validated directory.
        """
        parts = self._memory_parts(target)
        name = parts[-1]
        final = self.path.joinpath(*parts)
        if os.name == "nt":
            self._write_windows_note(parts, content, overwrite)
            return final
        fd = self._open_dirs(parts[:-1], create=True)
        try:
            try:
                existing = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if _stat.S_ISDIR(existing.st_mode):
                    raise VaultWriteError(f"refusing to replace a folder: {final}")
                if not overwrite:
                    raise MemoryExistsError(f"memory note already exists: {self.rel(final)}")
            tmp = f".{name}.{secrets.token_hex(6)}.tmp"
            file_fd = os.open(tmp, _FILE_FLAGS, 0o644, dir_fd=fd)
            try:
                with os.fdopen(file_fd, "w", encoding="utf-8") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                if not overwrite:
                    # Atomic create-only publish: link fails if the name appeared meanwhile.
                    try:
                        os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    except FileExistsError as exc:
                        raise MemoryExistsError(f"memory note already exists: {self.rel(final)}") from exc
                    os.unlink(tmp, dir_fd=fd)
                else:
                    os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp, dir_fd=fd)
                raise
        finally:
            os.close(fd)
        return final

    def init(self) -> list[Path]:
        """Create the ``_ai-memory/`` structure. Returns created paths. Idempotent."""
        created: list[Path] = []
        for folder in ["", *FOLDERS.values()]:
            parts = [AI_MEMORY, folder] if folder else [AI_MEMORY]
            if os.name == "nt":
                self._windows_dirs(self.root, parts, create=True, created=created)
            else:
                os.close(self._open_dirs(parts, create=True, created=created))
        if not self.exists_in_memory(self.index_note):
            self.update_index()
            created.append(self.index_note)
        return created

    def write_memory(
        self,
        kind: str,
        title: str,
        body: str,
        *,
        summary: str = "",
        tags: list[str] | None = None,
        source: str = "code772",
        overwrite: bool = False,
    ) -> Path:
        """Create an atomic memory note in the folder for ``kind``.

        An existing note is only replaced when ``overwrite=True`` is passed
        explicitly; otherwise :class:`MemoryExistsError` is raised.
        """
        norm_kind = kind.lower().rstrip("s")
        folder = FOLDERS.get(norm_kind, FOLDERS["fact"])
        prefix = KIND_PREFIXES.get(norm_kind, "")
        display_title = title.strip()
        if prefix and not display_title.lower().startswith(prefix.lower()):
            file_title = f"{prefix}{display_title}"
        else:
            file_title = display_title
        target = self.memory_dir / folder / f"{slugify(file_title)}.md"
        self._memory_parts(target)  # validates the destination before any IO
        created = _now_iso()
        if self.exists_in_memory(target):
            if not overwrite:
                raise MemoryExistsError(f"memory note already exists: {self.rel(target)}")
            old_meta, _ = parse_frontmatter(self.read_text(target) or "")
            created = str(old_meta.get("created", created))
        clean_tags = sorted({t.lstrip("#").strip() for t in (tags or []) if t and t.strip()} | {"ai-memory"})
        hub_name = HUB_NAMES.get(folder, "00-INDEX")
        meta = {
            "title": display_title,
            "summary": (summary or _first_line(body))[:160],
            "tags": clean_tags,
            "kind": norm_kind,
            "created": created,
            "updated": _now_iso(),
            "source": source,
        }
        note_body = f"# {display_title}\n\nUp: [[{hub_name}]]\n\n{body.strip()}"
        self.safe_write(target, render_frontmatter(meta, note_body), overwrite=overwrite)
        return target

    def memory_notes(self) -> list[MemoryNote]:
        notes: list[MemoryNote] = []
        if not self.has_memory_dir():
            return notes
        for folder in FOLDERS.values():
            base = self.memory_dir / folder
            try:
                files = sorted(f for f in base.glob("*.md") if not f.is_symlink())
            except OSError:
                continue
            for f in files:
                text = self.read_text(f) or ""
                meta, body = parse_frontmatter(text)
                tags = meta.get("tags") or []
                notes.append(
                    MemoryNote(
                        path=f,
                        title=str(meta.get("title") or f.stem),
                        summary=str(meta.get("summary") or _first_line(body)),
                        tags=[str(t) for t in tags] if isinstance(tags, list) else [str(tags)],
                    )
                )
        return notes

    def update_index(self) -> Path:
        """Regenerate ``_ai-memory/00-INDEX.md`` and per-category Hub MOCs for clean Graph View."""
        notes = self.memory_notes()
        lines = [
            "# AI Memory Index",
            "",
            "Compact map of content maintained by code772. One line per note.",
            "",
        ]
        by_folder: dict[str, list[MemoryNote]] = {}
        for note in notes:
            by_folder.setdefault(note.path.parent.name, []).append(note)
        now_iso = _now_iso()
        for folder in FOLDERS.values():
            title = FOLDER_TITLES[folder]
            hub_name = HUB_NAMES[folder]
            items = by_folder.get(folder, [])
            lines.append(f"## {title} ([[{hub_name}]])")
            hub_lines = [
                f"# {title}",
                "",
                "Up: [[00-INDEX]]",
                "",
            ]
            if not items:
                lines.append("- _(empty)_")
                hub_lines.append("- _(empty)_")
            for note in items:
                summary = note.summary.replace("\n", " ").strip()
                entry = f"- [[{note.path.stem}]] — {summary[:120]}" if summary else f"- [[{note.path.stem}]]"
                lines.append(entry)
                hub_lines.append(entry)
            lines.append("")
            hub_meta = {
                "title": hub_name,
                "tags": ["ai-memory", "hub", "moc"],
                "updated": now_iso,
                "source": "code772",
            }
            self.safe_write(self.memory_dir / f"{hub_name}.md", render_frontmatter(hub_meta, "\n".join(hub_lines)), overwrite=True)
        meta = {"title": "AI Memory Index", "tags": ["ai-memory", "moc"], "updated": now_iso, "source": "code772"}
        return self.safe_write(self.index_note, render_frontmatter(meta, "\n".join(lines)), overwrite=True)

    def has_memory_dir(self) -> bool:
        """``_ai-memory/`` exists as a real folder (raises PermissionError on TCC denial)."""
        return not self.memory_dir.is_symlink() and _is_dir(self.memory_dir)

    def project_summary(self, project: str) -> str:
        if not project:
            return ""
        target = self.memory_dir / FOLDERS["project"] / f"{slugify(project)}.md"
        text = self.read_text(target)
        if not text:
            return ""
        meta, body = parse_frontmatter(text)
        return str(meta.get("summary") or _first_line(body))


def _first_line(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped and not stripped.startswith(("---", "```")):
            return stripped[:160]
    return ""
