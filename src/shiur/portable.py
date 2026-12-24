"""Move the setup to another PC: `shiur pack-setup` on the old one, `shiur unpack-setup` on the new one.

What travels: `config.toml`, the files it names (catalog, style guide, intro, outro, logo layer),
`past_titles.txt`, and, only when asked, the database (lessons, what the system learned from the
titles, the quota ledger, the secret behind the review-page codes). Never travels: the videos in
`work/`, the logs. A plain zip holds private data: carry it on a USB stick, not by email.

The keys and sign-ins (Windows Credential Manager) travel only inside an ENCRYPTED pack
(`--with-secrets`): the whole zip is sealed with AES-256-GCM under a key derived from a passphrase
(scrypt), so a wrong passphrase or a changed byte is refused, never half-read. Without the passphrase
the file is useless, so it may go by cloud drive or email; the passphrase itself must not go with it.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .config import Config
from .errors import PermanentError
from .secrets import SecretStore

MANIFEST = "MANIFEST.json"
STATE = "state.db"
SECRETS = "secrets.json"
FORMAT = 1

MAGIC = b"SHIUR-SEALED-PACK-1\n"
_SALT, _NONCE = 16, 12
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}
MIN_PASSPHRASE = 10


def _key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, **_SCRYPT).derive(passphrase.encode("utf-8"))


def seal(data: bytes, passphrase: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(passphrase) < MIN_PASSPHRASE:
        raise PermanentError(f"the passphrase must be at least {MIN_PASSPHRASE} characters")
    salt, nonce = os.urandom(_SALT), os.urandom(_NONCE)
    return MAGIC + salt + nonce + AESGCM(_key(passphrase, salt)).encrypt(nonce, data, MAGIC)


def open_sealed(blob: bytes, passphrase: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(MAGIC):
        raise PermanentError("not a sealed setup pack")
    body = blob[len(MAGIC):]
    salt, nonce, sealed = body[:_SALT], body[_SALT:_SALT + _NONCE], body[_SALT + _NONCE:]
    try:
        return AESGCM(_key(passphrase, salt)).decrypt(nonce, sealed, MAGIC)
    except InvalidTag:
        raise PermanentError("wrong passphrase, or the file was damaged on the way") from None


def is_sealed(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(len(MAGIC)) == MAGIC


@dataclass
class PackReport:
    packed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # (path, why)
    state: bool = False
    secrets: list[str] = field(default_factory=list)  # names only, never values


def _wanted(cfg: Config, config_path: Path | None) -> list[str]:
    names = [str(config_path)] if config_path else []
    s, e = cfg.source, cfg.edit
    names += [s.catalog_path, s.style_guide_path, e.intro_path, e.outro_path, e.logo_path, cfg.shorts.outro_path,
              "past_titles.txt"]
    return [n for n in dict.fromkeys(names) if n]


def pack(cfg: Config, config_path: Path | None, out: Path, project_dir: Path, *, with_state: bool = False,
         secrets: dict[str, str] | None = None, passphrase: str | None = None) -> PackReport:
    """Write `out`: a zip, or with `passphrase` a sealed pack. Paths are kept relative to `project_dir`; a file
    outside it is reported, not packed. `secrets` (name -> value) are accepted only in a sealed pack."""
    if secrets and not passphrase:
        raise PermanentError("keys and sign-ins travel only in a sealed pack (a passphrase is required)")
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

    buffer = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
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
        if secrets:
            report.secrets = sorted(secrets)
            z.writestr(SECRETS, json.dumps(secrets))
        manifest = {
            "format": FORMAT, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": report.packed, "state": report.state, "secrets": report.secrets,
        }
        z.writestr(MANIFEST, json.dumps(manifest, indent=2))
    data = buffer.getvalue()
    out.write_bytes(seal(data, passphrase) if passphrase else data)
    return report


@dataclass
class UnpackReport:
    written: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # already there, not overwritten
    state: str = ""  # "written", "kept" or ""
    secrets_written: list[str] = field(default_factory=list)
    secrets_kept: list[str] = field(default_factory=list)


def _safe(name: str) -> bool:
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and ".." not in p.parts and "\\" not in name and ":" not in name


def unpack(zip_path: Path, project_dir: Path, data_dir: Path, *, force: bool = False, passphrase: str | None = None,
           store: SecretStore | None = None, allowed_secrets: Iterable[str] = ()) -> UnpackReport:
    report = UnpackReport()
    raw = zip_path.read_bytes()
    sealed_input = raw.startswith(MAGIC)
    if sealed_input:
        if not passphrase:
            raise PermanentError(f"{zip_path.name} is sealed: its passphrase is needed")
        raw = open_sealed(raw, passphrase)
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise PermanentError(f"{zip_path.name} is not a setup pack made by `shiur pack-setup`") from e
    with archive as z:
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
        carried: dict[str, str] = {}
        if manifest.get("secrets"):
            if not sealed_input:
                raise PermanentError(f"{zip_path.name}: keys in an unsealed pack are refused")
            carried = json.loads(z.read(SECRETS))
            allowed = set(allowed_secrets)
            unknown = sorted(set(carried) - allowed)
            if unknown or not all(isinstance(v, str) and v for v in carried.values()):
                raise PermanentError(f"{zip_path.name}: refusing unexpected secrets {unknown}")
            if store is None:
                raise PermanentError("this pack carries keys but no secret store was given")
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
        for name, value in sorted(carried.items()):
            if store.get(name) and not force:
                report.secrets_kept.append(name)
            else:
                store.set(name, value)
                report.secrets_written.append(name)
    return report
