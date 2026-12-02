"""Move the setup to another PC: `shiur pack-setup` on the old one, `shiur unpack-setup` on the new one.

What travels: `config.toml`, the files it names (catalog, style guide, intro, outro, logo layer),
`past_titles.txt`, and, only when asked, the database (lessons, what the system learned from the
titles, the quota ledger, the secret behind the review-page codes). What never travels: the keys and
sign-ins (Windows Credential Manager belongs to the user of that PC: enter them again there), the
videos in `work/`, the logs. The zip holds private data: carry it on a USB stick, not by email.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .config import Config
from .errors import PermanentError

MANIFEST = "MANIFEST.json"
STATE = "state.db"
FORMAT = 1


@dataclass
class PackReport:
    packed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # (path, why)
    state: bool = False


def _wanted(cfg: Config, config_path: Path | None) -> list[str]:
    names = [str(config_path)] if config_path else []
    s, e = cfg.source, cfg.edit
    names += [s.catalog_path, s.style_guide_path, e.intro_path, e.outro_path, e.logo_path, "past_titles.txt"]
    return [n for n in dict.fromkeys(names) if n]


def pack(cfg: Config, config_path: Path | None, out: Path, project_dir: Path, *, with_state: bool = False) -> PackReport:
    """Write `out` (a zip). Paths are kept relative to `project_dir`; a file outside it is reported, not packed."""
    report = PackReport()
    entries: list[tuple[Path, str]] = []
    for name in _wanted(cfg, config_path):
        path = Path(name)
        full = path if path.is_absolute() else project_dir / path
        if not full.is_file():
            if name != "past_titles.txt":  # optional
                report.skipped.append(f"{name}: not found")
            continue
        try:
            arc = full.resolve().relative_to(project_dir.resolve()).as_posix()
        except ValueError:
            report.skipped.append(f"{name}: outside the project folder, copy it by hand and fix its path in config.toml")
            continue
        entries.append((full, arc))

    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for full, arc in entries:
            z.write(full, arc)
            report.packed.append(arc)
        if with_state:
            if not cfg.db_path.is_file():
                raise PermanentError(f"no database at {cfg.db_path}")
            copy = Path(tmp) / STATE
            source = sqlite3.connect(f"file:{cfg.db_path.as_posix()}?mode=ro", uri=True)
            target = sqlite3.connect(copy)
            try:
                source.backup(target)  # a consistent copy even while the service is working
            finally:
                target.close()
                source.close()
            z.write(copy, STATE)
            report.state = True
        manifest = {
            "format": FORMAT, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": report.packed, "state": report.state,
        }
        z.writestr(MANIFEST, json.dumps(manifest, indent=2))
    return report


@dataclass
class UnpackReport:
    written: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # already there, not overwritten
    state: str = ""  # "written", "kept" or ""


def _safe(name: str) -> bool:
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and ".." not in p.parts and "\\" not in name and ":" not in name


def unpack(zip_path: Path, project_dir: Path, data_dir: Path, *, force: bool = False) -> UnpackReport:
    report = UnpackReport()
    with zipfile.ZipFile(zip_path) as z:
        try:
            manifest = json.loads(z.read(MANIFEST))
        except (KeyError, json.JSONDecodeError) as e:
            raise PermanentError(f"{zip_path.name} is not a setup pack made by `shiur pack-setup`") from e
        if manifest.get("format") != FORMAT:
            raise PermanentError(f"{zip_path.name}: unknown pack format {manifest.get('format')!r}")
        listed = list(manifest.get("files", []))
        bad = [n for n in listed if not _safe(n)]
        if bad:
            raise PermanentError(f"{zip_path.name}: refusing unsafe file names {bad}")
        for name in listed:
            target = project_dir / name
            if target.exists() and not force:
                report.kept.append(name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
            report.written.append(name)
        if manifest.get("state"):
            target = data_dir / STATE
            if target.exists() and not force:
                report.state = "kept"
            else:
                data_dir.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(STATE))
                report.state = "written"
    return report
