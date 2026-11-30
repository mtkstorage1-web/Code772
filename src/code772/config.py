"""Configuration model, presets, persistence and Obsidian vault auto-detection."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from code772.models import AgentId, Mode, RoleConfig, models_for

FALLBACK_VAULT = Path("/Users/kngightzzy/Documents/Obsidian/Obsidian")
OBSIDIAN_JSON = Path("~/Library/Application Support/obsidian/obsidian.json").expanduser()
QUOTA_SCRIPT = Path("~/agent-widget/stats.py").expanduser()


def config_dir() -> Path:
    default = Path("~/.config/code772")
    if os.name == "nt" and (appdata := os.environ.get("APPDATA")):
        default = Path(appdata) / "code772"
    return Path(os.environ.get("CODE772_CONFIG_DIR", default)).expanduser()


def data_dir() -> Path:
    return Path(os.environ.get("CODE772_DATA_DIR", _default_data_dir())).expanduser()


def _default_data_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or "~/AppData/Local").expanduser() / "code772"
    return Path(DEFAULT_DATA_DIR).expanduser()


def config_path() -> Path:
    return config_dir() / "config.json"


class StorageLocationError(ValueError):
    """Raised when app storage (index, sessions, config) would land inside the Obsidian vault."""


# macOS (APFS/HFS+ default) and Windows filesystems are case-insensitive; ``os.path.normcase``
# only folds case on Windows, so fold explicitly on macOS too.
_CASE_INSENSITIVE_FS = sys.platform == "darwin" or os.name == "nt"


def _canonical(path: Path | str) -> str:
    text = os.path.normcase(str(Path(path).expanduser().resolve()))
    return text.casefold() if _CASE_INSENSITIVE_FS else text


def path_inside(path: Path | str, root: Path | str) -> bool:
    """True when ``path`` is ``root`` or lies under it.

    Both sides are resolved (symlinks) and case-normalized, so ``~/Vault`` and
    ``~/vault`` on a case-insensitive filesystem count as the same location.
    An existing ancestor that is the same file as ``root`` (hard link / alias)
    also counts. Unresolvable paths are never reported as inside.
    """
    try:
        target, base = _canonical(path), _canonical(root)
    except (OSError, RuntimeError, ValueError):
        return False
    if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
        return True
    try:
        root_resolved = Path(root).expanduser().resolve()
        if not root_resolved.exists():
            return False
        for ancestor in (Path(path).expanduser().resolve(), *Path(path).expanduser().resolve().parents):
            if ancestor.exists() and same_file_identity(ancestor.stat(), root_resolved.stat()):
                return True
    except (OSError, RuntimeError, ValueError):
        return False
    return False


def same_file_identity(a: os.stat_result, b: os.stat_result) -> bool:
    return bool(a.st_ino and b.st_ino and os.path.samestat(a, b))


def ensure_outside_vault(target: Path | str, vault: Path | str | None, what: str) -> Path:
    """Return ``target`` if it canonically lies outside ``vault``; raise otherwise.

    SQLite, session JSON and config must never be synced by iCloud/Obsidian
    Sync or show up as vault content.
    """
    target = Path(target).expanduser()
    if vault is None:
        return target
    if path_inside(target, vault):
        raise StorageLocationError(f"{what} must live outside the Obsidian vault (got {target})")
    return target


DEFAULT_DATA_DIR = "~/.local/share/code772"


def fallback_data_dir(vault: Path | str | None) -> Path:
    """A data directory guaranteed to lie outside ``vault``.

    Tries ``CODE772_DATA_DIR`` (when set), the platform default
    and finally a per-user temp directory, returning the first candidate that is
    canonically outside the vault. Never returns a location the guard rejects;
    raises :class:`StorageLocationError` only when every candidate is inside it.
    """
    if os.name == "nt":
        # The Windows temp directory is normally already per-user.
        temp_name = "code772"
    else:
        temp_name = f"code772-{os.getuid()}"
    candidates = [data_dir(), _default_data_dir(), Path(tempfile.gettempdir()) / temp_name]
    for candidate in dict.fromkeys(candidates):
        try:
            return ensure_outside_vault(candidate, vault, "data directory")
        except StorageLocationError:
            continue
    raise StorageLocationError(f"no data directory outside the Obsidian vault {vault} is available")


def detect_vault(obsidian_json: Path | None = None, fallback: Path = FALLBACK_VAULT) -> Path:
    """Detect the user's Obsidian vault from Obsidian's own registry.

    Prefers the currently open vault, then the most recently used one, and
    falls back to ``fallback``. Never raises.
    """
    source = obsidian_json or OBSIDIAN_JSON
    if os.name == "nt":
        if obsidian_json is None:
            roaming = Path(os.environ.get("APPDATA") or "~/AppData/Roaming").expanduser()
            source = roaming / "obsidian" / "obsidian.json"
        if fallback == FALLBACK_VAULT:
            fallback = Path.home() / "Documents" / "Obsidian"
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    vaults = data.get("vaults") if isinstance(data, dict) else None
    if not isinstance(vaults, dict) or not vaults:
        return fallback
    entries = [v for v in vaults.values() if isinstance(v, dict) and v.get("path")]
    if not entries:
        return fallback
    def priority(entry: dict[str, Any]) -> tuple[bool, float]:
        try:
            timestamp = float(entry.get("ts") or 0)
        except (TypeError, ValueError, OverflowError):
            timestamp = 0
        return bool(entry.get("open")), timestamp

    entries.sort(key=priority, reverse=True)
    return Path(str(entries[0]["path"])).expanduser()


def default_roles() -> dict[AgentId, RoleConfig]:
    return {
        # Writes are opt-in per Worker: model output alone can never grant write access.
        agent: RoleConfig(agent=agent, effort="", worker=agent not in (AgentId.CODEX2, AgentId.CODEX3), write=False)
        for agent in AgentId
    }


@dataclass(slots=True)
class Budgets:
    thinker: int = 900
    worker: int = 450
    handoff: int = 350

    def to_dict(self) -> dict[str, int]:
        return {"thinker": self.thinker, "worker": self.worker, "handoff": self.handoff}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Budgets:
        data = data or {}
        return cls(
            thinker=max(50, int(data.get("thinker", 900))),
            worker=max(50, int(data.get("worker", 450))),
            handoff=max(50, int(data.get("handoff", 350))),
        )


@dataclass(slots=True)
class Config:
    thinker: AgentId = AgentId.GEMINI
    mode: Mode = Mode.AUTO
    roles: dict[AgentId, RoleConfig] = field(default_factory=default_roles)
    vault: Path | None = None
    cwd: Path = field(default_factory=Path.cwd)
    budgets: Budgets = field(default_factory=Budgets)
    distill_memory: bool = False  # model-proposed ```memory``` blocks are only persisted when opted in
    # The Thinker's own write permission (solo answers and auto planning turns). Independent of
    # every Worker RW toggle — including the Worker card of the agent that is currently Thinker.
    thinker_write: bool = False
    agy_auto: bool = False
    quota_path: Path | None = QUOTA_SCRIPT
    index_path: Path = field(default_factory=lambda: data_dir() / "index.sqlite")
    sessions_dir: Path = field(default_factory=lambda: data_dir() / "sessions")
    project: str = ""
    allow_mcp: bool = False
    obsidian_enabled: bool = False

    # ----------------------------------------------------------------- queries
    @property
    def thinker_role(self) -> RoleConfig:
        return self.roles[self.thinker]

    @property
    def thinker_effort(self) -> str:
        return self.thinker_role.effective_effort

    def enabled_workers(self, include_thinker: bool = True) -> list[RoleConfig]:
        return [
            r
            for agent, r in self.roles.items()
            if r.worker and (include_thinker or agent is not self.thinker)
        ]

    def resolved_vault(self) -> Path:
        return self.vault if self.vault is not None else detect_vault()

    # ----------------------------------------------------------------- mutation
    def set_thinker(self, agent: AgentId | str) -> None:
        self.thinker = AgentId.parse(agent)

    def set_model(self, agent: AgentId | str, model_id: str) -> str:
        role = self.roles[AgentId.parse(agent)]
        model_id = model_id.strip()
        if not model_id.isprintable() or model_id.startswith("-") or any(c.isspace() for c in model_id):
            raise ValueError("Enter a valid model ID without spaces.")
        role.set_model(model_id)
        return role.model_id

    def cycle_model(self, agent: AgentId | str) -> str:
        role = self.roles[AgentId.parse(agent)]
        ids = [spec.id for spec in models_for(role.agent)]
        index = ids.index(role.model_id) if role.model_id in ids else -1
        return self.set_model(role.agent, ids[(index + 1) % len(ids)])

    def cycle_effort(self, agent: AgentId | str) -> str:
        role = self.roles[AgentId.parse(agent)]
        spec = role.model_spec
        if role.effort in spec.efforts:
            index = spec.efforts.index(role.effort)
            role.effort = spec.efforts[(index + 1) % len(spec.efforts)]
        else:
            role.effort = spec.default_effort
        return role.effort

    def set_effort(self, agent: AgentId | str, effort: str) -> str:
        role = self.roles[AgentId.parse(agent)]
        spec = role.model_spec
        if effort not in (spec.efforts or ("",)):
            choices = ", ".join(spec.efforts)
            if not choices:
                raise ValueError(f"{spec.label} has a fixed thinking level")
            raise ValueError(f"invalid effort {effort!r} for {spec.label}. Choose from {choices}")
        role.effort = effort
        return effort

    def toggle_worker(self, agent: AgentId | str, value: bool | None = None) -> bool:
        role = self.roles[AgentId.parse(agent)]
        role.worker = (not role.worker) if value is None else bool(value)
        return role.worker

    def toggle_write(self, agent: AgentId | str, value: bool | None = None) -> bool:
        role = self.roles[AgentId.parse(agent)]
        role.write = (not role.write) if value is None else bool(value)
        return role.write

    def toggle_thinker_write(self, value: bool | None = None) -> bool:
        self.thinker_write = (not self.thinker_write) if value is None else bool(value)
        return self.thinker_write

    def toggle_distill(self, value: bool | None = None) -> bool:
        self.distill_memory = (not self.distill_memory) if value is None else bool(value)
        return self.distill_memory

    def toggle_obsidian(self, value: bool | None = None) -> bool:
        self.obsidian_enabled = not self.obsidian_enabled if value is None else bool(value)
        return self.obsidian_enabled

    # ----------------------------------------------------------------- persistence
    def to_dict(self) -> dict[str, Any]:
        return {
            "thinker": str(self.thinker),
            "mode": str(self.mode),
            "roles": {str(a): r.to_dict() for a, r in self.roles.items()},
            "vault": str(self.vault) if self.vault else None,
            "obsidian_enabled": self.obsidian_enabled,
            "budgets": self.budgets.to_dict(),
            "distill_memory": self.distill_memory,
            "thinker_write": self.thinker_write,
            "agy_auto": self.agy_auto,
            "allow_mcp": self.allow_mcp,
            "project": self.project,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Config:
        cfg = cls()
        try:
            cfg.thinker = AgentId.parse(data.get("thinker", "gemini"))
        except ValueError:
            pass
        try:
            cfg.mode = Mode.parse(data.get("mode", "auto"))
        except ValueError:
            pass
        roles = data.get("roles") or {}
        if isinstance(roles, dict):
            for key, raw in roles.items():
                try:
                    agent = AgentId.parse(key)
                    cfg.roles[agent] = RoleConfig.from_dict({**raw, "agent": agent})
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
        if data.get("vault"):
            cfg.vault = Path(str(data["vault"])).expanduser()
        try:
            cfg.budgets = Budgets.from_dict(data.get("budgets"))
        except (AttributeError, TypeError, ValueError, OverflowError):
            cfg.budgets = Budgets()
        cfg.obsidian_enabled = data.get("obsidian_enabled", False) is True
        cfg.distill_memory = data.get("distill_memory", False) is True
        cfg.thinker_write = data.get("thinker_write", False) is True
        cfg.agy_auto = bool(data.get("agy_auto", False))
        cfg.allow_mcp = data.get("allow_mcp", False) is True
        cfg.project = str(data.get("project", ""))
        return cfg

    def storage_vault(self) -> Path | None:
        """The vault that storage must stay out of (configured or auto-detected)."""
        try:
            return self.resolved_vault()
        except OSError:
            return None

    def save(self, path: Path | None = None) -> Path:
        target = ensure_outside_vault(path or config_path(), self.storage_vault(), "config")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(target)
        return target


def load_config(path: Path | None = None) -> Config:
    """Load config from disk; returns defaults when missing or corrupt."""
    source = path or config_path()
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Config()
    if not isinstance(data, dict):
        return Config()
    return Config.from_dict(data)


# --------------------------------------------------------------------- presets
@dataclass(frozen=True, slots=True)
class Preset:
    key: str
    label: str
    thinker: AgentId | None
    mode: Mode
    workers: tuple[AgentId, ...]


PRESETS: dict[str, Preset] = {
    "neon": Preset("neon", "Neon Thinker", AgentId.GEMINI, Mode.AUTO, (AgentId.CLAUDE, AgentId.CODEX)),
    "opus": Preset("opus", "Opus Thinker", AgentId.CLAUDE, Mode.AUTO, (AgentId.GEMINI, AgentId.CODEX)),
    "codex": Preset("codex", "Codex Thinker", AgentId.CODEX, Mode.AUTO, (AgentId.GEMINI, AgentId.CLAUDE)),
    "solo": Preset("solo", "Solo Direct", None, Mode.SOLO, ()),
}

PRESET_ALIASES = {
    "neon": "neon", "gemini": "neon", "neon-thinker": "neon",
    "opus": "opus", "claude": "opus", "opus-thinker": "opus",
    "codex": "codex", "gpt": "codex", "codex-thinker": "codex",
    "solo": "solo", "direct": "solo", "solo-direct": "solo",
}


def resolve_preset(name: str) -> Preset:
    key = PRESET_ALIASES.get(name.strip().lower().replace(" ", "-"))
    if key is None:
        raise ValueError(f"unknown preset {name!r} (neon, opus, codex, solo)")
    return PRESETS[key]


def apply_preset(cfg: Config, name: str) -> Preset:
    """Apply a preset to ``cfg`` in place and return it."""
    preset = resolve_preset(name)
    if preset.thinker is not None:
        cfg.thinker = preset.thinker
    cfg.mode = preset.mode
    for agent, role in cfg.roles.items():
        role.worker = agent in preset.workers
    return preset


def matching_preset(cfg: Config) -> str | None:
    """Return the key of the preset the config currently matches, if any."""
    workers = {a for a, r in cfg.roles.items() if r.worker}
    for key, preset in PRESETS.items():
        if cfg.mode is not preset.mode:
            continue
        if preset.thinker is not None and preset.thinker is not cfg.thinker:
            continue
        if workers == set(preset.workers):
            return key
    return None
