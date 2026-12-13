"""Move the keys and sign-ins to another PC with NO passphrase: a box only the new PC can open.

    NEW PC:  uv run python tools/keybox.py init                 # makes this PC's lock; writes transfer/<pc>.pub
    OLD PC:  uv run python tools/keybox.py seal <pc>.pub        # writes transfer/keys-for-<pc>.box
    NEW PC:  uv run python tools/keybox.py open <file>.box      # stores the keys here, then forgets the lock

How: `init` makes an X25519 key pair. The private half is kept in THIS PC's Windows Credential Manager
(this Windows user only) and never leaves it; only the public half (.pub) is carried to the old PC.
`seal` reads the pipeline's own keys from the old PC's Credential Manager (only the names in
SECRET_NAMES) and seals them to that public key (X25519 + HKDF-SHA256 + AES-256-GCM). The .box can
travel by chat, email or cloud: without the new PC's private half it is unreadable. `open` stores the
keys (an existing one is kept unless --force) and then deletes the private half, so the same box
cannot be opened again. Nothing here prints a key's value.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

MAGIC = b"SHIUR-KEYBOX-1\n"
LOCK = "transfer-lock"  # Credential Manager name of the private half (on the new PC only)
INFO = b"shiur-pipeline keybox v1"


def _names() -> tuple[str, ...]:
    from shiur.cli import SECRET_NAMES

    return SECRET_NAMES


def _derive(shared: bytes, eph_pub: bytes, recipient_pub: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=eph_pub + recipient_pub, info=INFO).derive(shared)


def _raw(public_key) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def make_lock() -> tuple[bytes, bytes]:
    """(private, public) raw 32-byte halves."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    private = X25519PrivateKey.generate()
    raw_private = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                        serialization.NoEncryption())
    return raw_private, _raw(private.public_key())


def seal(secrets: dict[str, str], recipient_pub: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ephemeral = X25519PrivateKey.generate()
    eph_pub = _raw(ephemeral.public_key())
    key = _derive(ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient_pub)), eph_pub, recipient_pub)
    nonce = os.urandom(12)
    return MAGIC + eph_pub + nonce + AESGCM(key).encrypt(nonce, json.dumps(secrets).encode("utf-8"), MAGIC + eph_pub)


def unseal(blob: bytes, raw_private: bytes) -> dict[str, str]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 32 + 12 + 16:
        raise ValueError("not a keybox file")
    body = blob[len(MAGIC):]
    eph_pub, nonce, sealed = body[:32], body[32:44], body[44:]
    private = X25519PrivateKey.from_private_bytes(raw_private)
    key = _derive(private.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub, _raw(private.public_key()))
    try:
        data = AESGCM(key).decrypt(nonce, sealed, MAGIC + eph_pub)
    except InvalidTag:
        raise ValueError("this box was not made for this PC's lock, or it was damaged on the way") from None
    return json.loads(data)


def store_secrets(store, carried: dict[str, str], allowed, force: bool) -> tuple[list[str], list[str]]:
    unknown = sorted(set(carried) - set(allowed))
    if unknown or not all(isinstance(v, str) and v for v in carried.values()):
        raise ValueError(f"refusing unexpected entries {unknown}")
    written, kept = [], []
    for name, value in sorted(carried.items()):
        if store.get(name) and not force:
            kept.append(name)
        else:
            store.set(name, value)
            written.append(name)
    return written, kept


def _safe_pc_name() -> str:
    name = "".join(c for c in socket.gethostname() if c.isascii() and (c.isalnum() or c in "-_"))
    return name or "new-pc"


def main(argv: list[str] | None = None) -> int:
    from shiur.secrets import default_store

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("init", help="NEW PC: make this PC's lock and write its public half")
    q.add_argument("--out", type=Path)
    q.add_argument("--force", action="store_true", help="replace an existing lock (an older .pub stops working)")
    q = sub.add_parser("seal", help="OLD PC: seal this PC's keys to the new PC's public half")
    q.add_argument("pub", type=Path)
    q.add_argument("--out", type=Path)
    q = sub.add_parser("open", help="NEW PC: store the keys from a box, then forget the lock")
    q.add_argument("box", type=Path)
    q.add_argument("--force", action="store_true", help="replace keys already stored here")
    args = p.parse_args(argv)
    store = default_store()

    if args.cmd == "init":
        if store.get(LOCK) and not args.force:
            print("This PC already has a lock (use --force to make a new one; an older .pub then stops working).")
            return 1
        private, public = make_lock()
        store.set(LOCK, base64.b64encode(private).decode())
        out = args.out or Path("transfer") / f"{_safe_pc_name()}.pub"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(base64.b64encode(public).decode() + "\n", encoding="ascii")
        print(f"Lock made. Its private half stays in this PC's Credential Manager.\nPublic half: {out}"
              "\nCarry it to the old PC and run there:  uv run python tools/keybox.py seal <that file>")
        return 0

    if args.cmd == "seal":
        recipient = base64.b64decode(args.pub.read_text(encoding="ascii").strip())
        if len(recipient) != 32:
            print(f"{args.pub} is not a public half made by `keybox.py init`.")
            return 1
        secrets = {name: v for name in _names() if (v := store.get(name))}
        if not secrets:
            print("No keys or sign-ins are stored on this PC; nothing to seal.")
            return 1
        out = args.out or Path("transfer") / f"keys-for-{args.pub.stem}.box"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(seal(secrets, recipient))
        print(f"Sealed {len(secrets)} key(s)/sign-in(s): {', '.join(sorted(secrets))}\nWrote {out}"
              "\nOnly the PC that made the .pub can open it, so it may go by chat, email or cloud.")
        return 0

    lock = store.get(LOCK)
    if not lock:
        print("This PC has no lock (run `keybox.py init` first, then seal a new box with its .pub).")
        return 1
    try:
        carried = unseal(args.box.read_bytes(), base64.b64decode(lock))
        written, kept = store_secrets(store, carried, _names(), args.force)
    except ValueError as e:
        print(f"Not opened: {e}. Nothing was stored.")
        return 1
    store.delete(LOCK)
    for name in written:
        print(f"  stored {name}")
    for name in kept:
        print(f"  kept the {name} already stored here (use --force to replace it)")
    print("Done. The lock was deleted, so this box cannot be opened again. Next: uv run shiur doctor --online")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
