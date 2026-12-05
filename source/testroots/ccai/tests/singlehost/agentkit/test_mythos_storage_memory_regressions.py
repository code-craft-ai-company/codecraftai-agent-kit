"""
    Regression tests (Mythos scan, December 2026) for local storage and memory stores.

    MYT-005 (LocalStorageService path traversal), MYT-309 (unhashable metadata in the
    memory index), MYT-310 (expiration not enforced), MYT-659 (file store identifiers).

    Each test failed before the corresponding fix (Mythos scan, December 2026).
    Everything happens under a fresh temporary directory.
"""

import os
import tempfile
import time

from ccai.agentkit.expirationpolicy import ExpirationPolicy
from ccai.agentkit.filedeadletterstore import FileDeadLetterStore
from ccai.agentkit.deadletterentry import DeadLetterEntry
from ccai.agentkit.errors import SemanticError
from ccai.agentkit.filememorystore import FileMemoryStore
from ccai.agentkit.inmemorystore import InMemoryStore
from ccai.agentkit.memoryentry import MemoryEntry
from ccai.agentkit.memoryquery import MemoryQuery
from ccai.agentkit.memoryscope import MemoryScope
from ccai.agentkit.platform.adapters.localplatformadapter import LocalStorageService
from ccai.agentkit.platform.errors import StorageError
from ccai.agentkit.platform.platformtype import PlatformType


# --------------------------------------------------------------------------
# MYT-005
# --------------------------------------------------------------------------

def _storage(root):
    base = os.path.join(root, "store")
    os.makedirs(base)
    return LocalStorageService(PlatformType.LOCAL, base_directory=base)


def test_myt005_put_object_cannot_escape_store():
    with tempfile.TemporaryDirectory() as root:
        svc = _storage(root)
        refused = False
        try:
            svc.put_object("bucket", "../../escaped.txt", b"data")
        except StorageError:
            refused = True
        assert refused is True, "the path was not refused"
        assert not os.path.exists(os.path.join(root, "escaped.txt")), "object written outside the store"
    return


def test_myt005_absolute_key_cannot_escape_store():
    with tempfile.TemporaryDirectory() as root:
        svc = _storage(root)
        target = os.path.join(root, "absolute.txt")
        refused = False
        try:
            svc.put_object("bucket", target, b"data")
        except StorageError:
            refused = True
        assert refused is True, "the path was not refused"
        assert not os.path.exists(target), "absolute object key wrote outside the store"
    return


def test_myt005_get_object_cannot_read_outside_store():
    with tempfile.TemporaryDirectory() as root:
        svc = _storage(root)
        svc.create_container("bucket")
        os.makedirs(os.path.join(root, "precious"))
        with open(os.path.join(root, "precious", "keep.txt"), "wb") as fh:
            fh.write(b"x")
        content = None
        refused = False
        try:
            content = svc.get_object("bucket", "../../precious/keep.txt").content
        except StorageError:
            refused = True
        assert refused is True, "the path was not refused"
        assert content != b"x", "read a file outside the store"
    return


def test_myt005_delete_container_cannot_remove_sibling_directory():
    with tempfile.TemporaryDirectory() as root:
        svc = _storage(root)
        sibling = os.path.join(root, "precious")
        os.makedirs(sibling)
        refused = False
        try:
            svc.delete_container("../precious")
        except StorageError:
            refused = True
        assert refused is True, "the path was not refused"
        assert os.path.isdir(sibling), "delete_container removed a directory outside the store"
    return


def test_myt005_nested_keys_still_work():
    with tempfile.TemporaryDirectory() as root:
        svc = _storage(root)
        svc.put_object("bucket", "a/b/c.txt", b"data")
        assert svc.get_object("bucket", "a/b/c.txt").content == b"data"
        assert svc.list_objects("bucket") == [os.path.join("a", "b", "c.txt")]
    return


# --------------------------------------------------------------------------
# MYT-309
# --------------------------------------------------------------------------

def test_myt309_list_metadata_value_can_be_stored():
    store = InMemoryStore("m")
    store.store(MemoryEntry("hello", MemoryScope.AGENT, metadata={"labels": ["a", "b"]}))
    return


def test_myt309_failed_store_does_not_make_file_store_unopenable():
    with tempfile.TemporaryDirectory() as root:
        store = FileMemoryStore("primary", root)
        store.store(MemoryEntry("hello", MemoryScope.AGENT, metadata={"labels": ["a", "b"]}))
        reopened = FileMemoryStore("primary", root)   # must open again
        found = reopened.search(MemoryQuery(metadata={"labels": ["a", "b"]}))
        assert found.total_count == 1, "a list metadata value is not searchable after reopening"
    return


# --------------------------------------------------------------------------
# MYT-310
# --------------------------------------------------------------------------

def test_myt310_expired_entry_not_returned():
    store = InMemoryStore("m", expiration_policy=ExpirationPolicy(default_ttl=0.01))
    entry = MemoryEntry("short-lived", MemoryScope.AGENT)
    store.store(entry)
    time.sleep(0.05)
    assert store.retrieve(entry.identifier) is None, "expired entry still returned by retrieve()"
    assert store.search(MemoryQuery()).total_count == 0, "expired entry still returned by search()"
    return


def test_myt310_expired_entries_are_cleaned_up_opportunistically():
    store = InMemoryStore("m", expiration_policy=ExpirationPolicy(default_ttl=0.01, cleanup_interval=0.0))
    store.store(MemoryEntry("short-lived", MemoryScope.AGENT))
    time.sleep(0.05)
    store.search(MemoryQuery())
    assert store.count == 0, "the expired entry was not cleaned up"
    return


# --------------------------------------------------------------------------
# MYT-659
# --------------------------------------------------------------------------

def test_myt659_memory_identifier_cannot_escape_directory():
    with tempfile.TemporaryDirectory() as root:
        store_dir = os.path.join(root, "store")
        store = FileMemoryStore("primary", store_dir)
        refused = False
        try:
            store.store(MemoryEntry("x", MemoryScope.AGENT, identifier="../escaped"))
        except SemanticError:
            refused = True
        assert refused is True, "an unsafe identifier was not refused"
        assert not os.path.exists(os.path.join(root, "escaped.json")), "entry file written outside the store"
    return


def test_myt659_dead_letter_identifier_cannot_escape_directory():
    with tempfile.TemporaryDirectory() as root:
        store_dir = os.path.join(root, "dlq")
        store = FileDeadLetterStore(store_dir)
        entry = DeadLetterEntry(operation_type="op", payload={}, exception_info="e", retry_attempts=0,
                                source_component="c", agent_identifier="a", identifier="../escaped")
        refused = False
        try:
            store.store(entry)
        except SemanticError:
            refused = True
        assert refused is True, "an unsafe identifier was not refused"
        assert not os.path.exists(os.path.join(root, "escaped.json")), "dead letter written outside the store"
    return
