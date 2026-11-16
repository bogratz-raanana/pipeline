"""The secret stores. The Windows one is tried for real (a throwaway entry that is removed again)."""

import sys
import uuid

import pytest

from shiur.secrets import MemoryStore, WindowsCredentialStore


def exercise(store):
    name = f"test-{uuid.uuid4().hex}"
    try:
        assert store.get(name) is None
        store.set(name, "sékret ערברית \u2603 " * 20)  # long, non-ASCII
        assert store.get(name) == "sékret ערברית \u2603 " * 20
        store.set(name, "second")
        assert store.get(name) == "second"
    finally:
        store.delete(name)
    assert store.get(name) is None
    store.delete(name)  # deleting what is not there is fine


def test_memory_store():
    exercise(MemoryStore())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_windows_credential_store_round_trip():
    exercise(WindowsCredentialStore())
