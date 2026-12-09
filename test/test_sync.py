"""The sync record and the comparison of files with their objects"""

# -- Imports ------------------------------------------------------------------

import os
from pathlib import Path

from conftest import Server, credentials
from pytest import fixture

from icoremote.s3.client import file_sha256
from icoremote.s3.store import S3Store
from icoremote.store import RemoteObject
from icoremote.sync import SyncRecord, SyncStatus, compare

# -- Helpers ------------------------------------------------------------------


@fixture(name="record")
def fixture_record(tmp_path: Path) -> SyncRecord:
    """Record in a new folder"""

    return SyncRecord(tmp_path / "state" / "sync.json")


@fixture(name="local")
def fixture_local(tmp_path: Path) -> Path:
    """A local file"""

    path = tmp_path / "file.bin"
    path.write_bytes(b"content")
    return path


def remote(local: Path, **fields) -> RemoteObject:
    """The object of the local file, unless fields say otherwise"""

    values = {
        "remote_id": "file.bin",
        "name": "file.bin",
        "size": local.stat().st_size,
        "etag": "e1",
        "last_modified": "2026-01-01T00:00:00Z",
        "details": {"sha256": file_sha256(local)},
    }
    values.update(fields)
    return RemoteObject(**values)  # type: ignore[arg-type]


# -- Tests: without a server --------------------------------------------------


def test_no_object(local: Path, record: SyncRecord) -> None:
    """No remote object"""

    assert compare("file.bin", local, None, record) == SyncStatus.NOT_UPLOADED


def test_same_content_is_up_to_date(local: Path, record: SyncRecord) -> None:
    """Same hash, no history needed"""

    assert (
        compare("file.bin", local, remote(local), record)
        == SyncStatus.UP_TO_DATE
    )


def test_synced_file_is_not_read_again(
    local: Path, record: SyncRecord, monkeypatch
) -> None:
    """A file that did not change since the sync is not hashed"""

    obj = remote(local)
    record.record("file.bin", local, obj)
    monkeypatch.setattr(
        "icoremote.sync.file_sha256",
        lambda path: (_ for _ in ()).throw(AssertionError("read")),
    )

    assert compare("file.bin", local, obj, record) == SyncStatus.UP_TO_DATE


def test_local_change_is_outdated(local: Path, record: SyncRecord) -> None:
    """The file changed after the sync, the object did not"""

    obj = remote(local)
    record.record("file.bin", local, obj)
    local.write_bytes(b"changed locally")

    assert compare("file.bin", local, obj, record) == SyncStatus.OUTDATED


def test_remote_change_is_remote_changed(
    local: Path, record: SyncRecord
) -> None:
    """The object changed after the sync, the file did not"""

    record.record("file.bin", local, remote(local))
    other = remote(local, etag="e2", details={"sha256": "f" * 64})

    assert (
        compare("file.bin", local, other, record) == SyncStatus.REMOTE_CHANGED
    )


def test_both_changed_is_remote_changed(
    local: Path, record: SyncRecord
) -> None:
    """A conflict is reported as a change of the object (the user decides)"""

    record.record("file.bin", local, remote(local))
    local.write_bytes(b"changed locally")
    other = remote(local, etag="e2", details={"sha256": "f" * 64})

    assert (
        compare("file.bin", local, other, record) == SyncStatus.REMOTE_CHANGED
    )


def test_without_history_the_newer_wins(
    local: Path, record: SyncRecord
) -> None:
    """No record: compare the modification times"""

    different = {"sha256": "f" * 64}
    os.utime(local, (1_800_000_000, 1_800_000_000))
    older = remote(
        local, details=different, last_modified="2026-01-01T00:00:00Z"
    )
    newer = remote(
        local, details=different, last_modified="2099-01-01T00:00:00Z"
    )

    assert compare("file.bin", local, older, record) == SyncStatus.OUTDATED
    assert (
        compare("file.bin", local, newer, record) == SyncStatus.REMOTE_CHANGED
    )


def test_object_without_index_compares_sizes(
    local: Path, record: SyncRecord
) -> None:
    """An object that someone else uploaded has no hash"""

    same = remote(local, details={})
    other = remote(
        local, details={}, size=3, last_modified="2000-01-01T00:00:00Z"
    )

    assert compare("file.bin", local, same, record) == SyncStatus.UP_TO_DATE
    assert compare("file.bin", local, other, record) == SyncStatus.OUTDATED


def test_record_survives_a_restart(local: Path, tmp_path: Path) -> None:
    """Entries and hashes are in the file"""

    path = tmp_path / "sync.json"
    first = SyncRecord(path)
    entry = first.record("file.bin", local, remote(local))

    second = SyncRecord(path)

    assert second.entry("file.bin") == entry
    assert second.local_sha256("file.bin", local) == file_sha256(local)
    second.forget("file.bin")
    assert SyncRecord(path).entry("file.bin") is None


def test_damaged_record_is_empty(tmp_path: Path) -> None:
    """A record that is not JSON starts again"""

    path = tmp_path / "sync.json"
    path.write_text("{broken")

    assert SyncRecord(path).entry("x") is None


# -- Tests: with a server -----------------------------------------------------


def test_with_a_real_store(
    server: Server, store: S3Store, local: Path, record: SyncRecord
) -> None:
    """Upload, local change, update, change by someone else"""

    def status() -> SyncStatus:
        objects = {o.name: o for o in store.list_with_index()}
        return compare("file.bin", local, objects.get("file.bin"), record)

    assert status() == SyncStatus.NOT_UPLOADED

    uploaded = store.upload(local, "file.bin", {"k": 1})
    record.record("file.bin", local, uploaded)
    assert status() == SyncStatus.UP_TO_DATE

    local.write_bytes(b"edited here")
    assert status() == SyncStatus.OUTDATED

    updated = store.replace("file.bin", local, expected_etag=uploaded.etag)
    record.record("file.bin", local, updated)
    assert status() == SyncStatus.UP_TO_DATE

    # Someone else (another host) replaces the object
    elsewhere = local.parent / "elsewhere.bin"
    elsewhere.write_bytes(b"edited elsewhere")
    S3Store(store.target, credentials()).replace("file.bin", elsewhere)
    assert status() == SyncStatus.REMOTE_CHANGED
    assert server.name
