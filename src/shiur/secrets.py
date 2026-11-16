"""Where the keys and tokens live: Windows Credential Manager, never a file in the project.

`shiur secrets set anthropic` stores the API key; the OAuth logins store their refresh tokens here too.
Nothing in this module prints or logs a secret. Two stores: `WindowsCredentialStore` (ctypes, no extra
package) and `MemoryStore` (tests and other systems).
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Protocol

from .errors import PermanentError

PREFIX = "shiur-pipeline/"


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        self._data[name] = value

    def delete(self, name: str) -> None:
        self._data.pop(name, None)


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class WindowsCredentialStore:
    """Generic credentials of the current Windows user (visible in Control Panel > Credential Manager)."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise PermanentError("the Windows Credential Manager is only available on Windows")
        self._adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
        self._adv.CredReadW.restype = wintypes.BOOL
        self._adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
        self._adv.CredWriteW.restype = wintypes.BOOL
        self._adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._adv.CredDeleteW.restype = wintypes.BOOL
        self._adv.CredFree.argtypes = [ctypes.c_void_p]

    def get(self, name: str) -> str | None:
        pointer = ctypes.POINTER(_CREDENTIAL)()
        if not self._adv.CredReadW(PREFIX + name, CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == ERROR_NOT_FOUND:
                return None
            raise PermanentError(f"could not read the credential {name!r} (Windows error {ctypes.get_last_error()})")
        try:
            cred = pointer.contents
            return ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize).decode("utf-16-le")
        finally:
            self._adv.CredFree(pointer)

    def set(self, name: str, value: str) -> None:
        blob = value.encode("utf-16-le")
        buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = _CREDENTIAL()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = PREFIX + name
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "shiur"
        if not self._adv.CredWriteW(ctypes.byref(cred), 0):
            raise PermanentError(f"could not store the credential {name!r} (Windows error {ctypes.get_last_error()})")

    def delete(self, name: str) -> None:
        if not self._adv.CredDeleteW(PREFIX + name, CRED_TYPE_GENERIC, 0):
            if ctypes.get_last_error() != ERROR_NOT_FOUND:
                raise PermanentError(f"could not delete the credential {name!r}")


def default_store() -> SecretStore:
    return WindowsCredentialStore() if sys.platform == "win32" else MemoryStore()
