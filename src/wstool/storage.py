"""Private user data, separate from immutable package resources."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys


def valid_segment(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        return False
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    return not value.endswith(".") and value.split(".")[0].upper() not in reserved


def system_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "wstool"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "wstool"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "wstool"


@dataclass(frozen=True)
class Storage:
    root: Path

    @classmethod
    def discover(cls, explicit: Path | None = None, cwd: Path | None = None) -> "Storage":
        override = explicit or os.environ.get("WSTOOL_DATA_DIR")
        if override:
            return cls(Path(override).expanduser().resolve())
        start = (cwd or Path.cwd()).resolve()
        for parent in (start, *start.parents):
            candidate = parent / ".wstool-local"
            if candidate.is_dir():
                return cls(candidate)
        return cls(system_data_dir())

    def initialize(self, project: Path | None = None) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("archetypes", "templates"):
            (self.root / name).mkdir(exist_ok=True, mode=0o700)
        if project is not None:
            ignore = project / ".gitignore"
            text = ignore.read_text() if ignore.exists() else ""
            if "/.wstool-local/" not in text.splitlines():
                ignore.write_text(text + ("\n" if text and not text.endswith("\n") else "") + "/.wstool-local/\n")
