"""Local session persistence & resume (``~/.local/share/code772/sessions/``)."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

from code772.config import ensure_outside_vault
from code772.models import SessionState

NEW_SESSION = "__new__"  # picker option id for "start a new session"; never a listed storage id


@dataclass(slots=True)
class SessionSummary:
    id: str
    title: str
    thinker: str
    turns: int
    updated: float
    preview: str = ""

    @property
    def label(self) -> str:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.updated))
        return f"{when} · {self.title} · {self.thinker} · {self.turns} turns"


def _preview(session: SessionState) -> str:
    """One-line muted preview of the most recent non-empty message."""
    for m in reversed(session.messages):
        text = " ".join(str(getattr(m, "content", "") or "").split())
        if text:
            return text[:140]
    return ""


class SessionStore:
    """Session JSON files keyed by their *storage id* (the file stem).

    The storage id — never the id embedded in the JSON — names the file, the
    picker option and the loaded session, so copied or hand-edited files can
    neither collide nor load the wrong session. Invalid files are skipped
    individually. The directory must lie outside the Obsidian vault.
    """

    def __init__(self, directory: Path | str, *, vault: Path | str | None = None) -> None:
        self.dir = Path(directory).expanduser()
        self.vault: Path | None = None
        self.set_vault(vault)

    def set_vault(self, vault: Path | str | None) -> None:
        """Bind the vault that sessions must stay out of (validated immediately)."""
        ensure_outside_vault(self.dir, vault, "sessions directory")
        self.vault = Path(vault).expanduser() if vault is not None else None

    @staticmethod
    def storage_id(session_id: str) -> str:
        safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")
        if not safe:
            raise ValueError("invalid session id")
        return safe

    def _path(self, session_id: str) -> Path:
        return self.dir / f"{self.storage_id(session_id)}.json"

    def save(self, session: SessionState) -> Path:
        ensure_outside_vault(self.dir, self.vault, "sessions directory")
        self.dir.mkdir(parents=True, exist_ok=True)
        session.id = self.storage_id(session.id)
        session.updated = time.time()
        target = self._path(session.id)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_text(json.dumps(session.to_dict(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
        return target

    def load(self, storage_id: str) -> SessionState | None:
        if storage_id == NEW_SESSION:
            return None
        try:
            data = json.loads(self._path(storage_id).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            session = SessionState.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return None
        session.id = self.storage_id(storage_id)  # storage id is authoritative
        return session

    def list(self, limit: int = 50) -> list[SessionSummary]:
        out: list[SessionSummary] = []
        try:
            files = sorted(self.dir.glob("*.json"))
        except OSError:
            return out
        for f in files:
            summary = self._summary(f)
            if summary is not None:
                out.append(summary)
        out.sort(key=lambda s: (s.updated, s.id), reverse=True)
        return out[:limit]

    def _summary(self, f: Path) -> SessionSummary | None:
        """Summarise a session file, validating it exactly as :meth:`load` does.

        Anything the loader would reject (invalid mode/thinker, bad messages…)
        is never listed, so the picker cannot offer an unopenable session.
        """
        try:
            storage = self.storage_id(f.stem)
            if storage != f.stem or storage == NEW_SESSION:
                return None
            data = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            session = SessionState.from_dict(data)
            updated_raw = data.get("updated")
            updated = float(updated_raw) if updated_raw is not None else f.stat().st_mtime
            if not math.isfinite(updated) or updated < 0:
                return None
            time.localtime(updated)  # rejects out-of-range timestamps before the picker renders them
            return SessionSummary(
                id=storage,
                title=" ".join(str(session.title).split())[:80] or "Untitled",
                thinker=str(session.thinker),
                turns=sum(1 for m in session.messages if m.role == "user"),
                updated=updated,
                preview=_preview(session),
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return None

    def latest(self) -> SessionState | None:
        for item in self.list():
            session = self.load(item.id)
            if session is not None:
                return session
        return None

    def delete(self, session_id: str) -> bool:
        try:
            self._path(session_id).unlink()
            return True
        except (OSError, ValueError):
            return False
