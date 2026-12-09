"""The S3 store (recordings with index objects) on real S3 servers"""

# -- Imports ------------------------------------------------------------------

import json
from pathlib import Path

from conftest import Server, credentials, reader_credentials
from pytest import raises, skip

from icoremote import RemoteStore
from icoremote.errors import (
    AuthorizationError,
    ConflictError,
    ObjectNotFoundError,
    RemoteResponseError,
)
from icoremote.s3.client import S3Credentials, file_sha256
from icoremote.s3.store import S3Store

# -- Tests --------------------------------------------------------------------

INDEX = {"index_schema_version": 1, "sources": [{"name": "sth1"}]}


def test_store_is_a_remote_store(store: S3Store) -> None:
    """The store implements the interface"""

    assert isinstance(store, RemoteStore)


def test_upload_list_download(
    store: S3Store, sample: Path, tmp_path: Path
) -> None:
    """The recording and its index; the listing shows only the recording"""

    store.authenticate()

    uploaded = store.upload(sample, "run 1.hdf5", INDEX)
    objects = store.list_objects()

    assert store.is_authenticated()
    assert [(o.remote_id, o.name, o.size) for o in objects] == [
        ("run 1.hdf5", "run 1.hdf5", sample.stat().st_size)
    ]
    assert uploaded.etag == objects[0].etag
    index = store.get_index("run 1.hdf5")
    assert index is not None
    assert index["recording"] == INDEX
    assert index["sha256"] == file_sha256(sample)
    assert index["size"] == sample.stat().st_size

    target = tmp_path / "back.hdf5"
    store.download("run 1.hdf5", target)
    assert target.read_bytes() == sample.read_bytes()


def test_upload_does_not_overwrite(store: S3Store, sample: Path) -> None:
    """A second upload of the same name is a conflict"""

    store.upload(sample, "a.hdf5", INDEX)

    with raises(ConflictError):
        store.upload(sample, "a.hdf5", INDEX)


def test_replace_with_expected_etag(
    store: S3Store, sample: Path, tmp_path: Path
) -> None:
    """The update refuses to overwrite a change that happened in between"""

    first = store.upload(sample, "a.hdf5", INDEX)
    changed = tmp_path / "changed.bin"
    changed.write_bytes(b"new content")

    with raises(ConflictError):
        store.replace("a.hdf5", changed, expected_etag="not the etag")
    assert store.list_objects()[0].etag == first.etag

    second = store.replace("a.hdf5", changed, expected_etag=first.etag)

    assert second.etag != first.etag
    index = store.get_index("a.hdf5")
    assert index is not None
    assert index["sha256"] == file_sha256(changed)
    assert index["recording"] == INDEX, "the index keeps its metadata"


def test_replace_with_new_metadata(store: S3Store, sample: Path) -> None:
    """Metadata given to ``replace`` replaces the old"""

    store.upload(sample, "a.hdf5", INDEX)

    store.replace("a.hdf5", sample, {"computations": ["rms"]})

    index = store.get_index("a.hdf5")
    assert index is not None
    assert index["recording"] == {"computations": ["rms"]}


def test_missing_index(store: S3Store) -> None:
    """A recording without index (uploaded by someone else)"""

    store.client.put_bytes("plain.bin", b"data")

    assert store.get_index("plain.bin") is None
    assert [o.name for o in store.list_objects()] == ["plain.bin"]


def test_list_indexes_fetches_only_changes(
    store: S3Store, sample: Path, monkeypatch
) -> None:
    """The second listing of the indexes reads nothing that did not change"""

    store.upload(sample, "a.hdf5", INDEX)
    store.upload(sample, "b.hdf5", INDEX)
    fetched: list[str] = []
    original = store.client.get_bytes

    def counting(key: str, max_bytes: int = 0) -> bytes:
        fetched.append(key)
        return original(key, max_bytes) if max_bytes else original(key)

    monkeypatch.setattr(store.client, "get_bytes", counting)

    first = store.list_indexes()
    assert sorted(first) == ["a.hdf5", "b.hdf5"]
    assert len(fetched) == 2

    fetched.clear()
    store.list_indexes()
    assert fetched == []

    store.replace("b.hdf5", sample, {"changed": True})
    fetched.clear()
    third = store.list_indexes()
    assert fetched == [".index/b.hdf5.json"]
    assert third["b.hdf5"]["recording"] == {"changed": True}


def test_damaged_download_keeps_the_old_file(
    store: S3Store, tmp_path: Path
) -> None:
    """A download whose SHA-256 does not match is refused"""

    store.client.put_bytes("bad.bin", b"data", metadata={"sha256": "0" * 64})
    target = tmp_path / "keep.bin"
    target.write_bytes(b"old")

    with raises(RemoteResponseError, match="damaged"):
        store.download("bad.bin", target)

    assert target.read_bytes() == b"old"
    assert not (tmp_path / "keep.bin.part").exists()


def test_download_missing(store: S3Store, tmp_path: Path) -> None:
    """Download of a recording that is not there"""

    with raises(ObjectNotFoundError):
        store.download("missing.bin", tmp_path / "x")


def test_prefix(server: Server, bucket: str, sample: Path) -> None:
    """Everything of a target is below its prefix"""

    inner = S3Store(server.target(bucket, prefix="site/a"), credentials())
    other = S3Store(server.target(bucket, prefix="site/b"), credentials())

    inner.upload(sample, "x.hdf5", INDEX)
    other.upload(sample, "y.hdf5", INDEX)

    assert [o.name for o in inner.list_objects()] == ["x.hdf5"]
    assert sorted(inner.list_indexes()) == ["x.hdf5"]
    keys = sorted(item.key for item in inner.client.list_objects())
    assert keys == [
        "site/a/.index/x.hdf5.json",
        "site/a/x.hdf5",
        "site/b/.index/y.hdf5.json",
        "site/b/y.hdf5",
    ]


def test_authenticate_errors(server: Server, bucket: str) -> None:
    """Wrong secret and unknown bucket"""

    wrong = S3Store(
        server.target(bucket), S3Credentials(credentials().access_key_id, "x")
    )
    with raises(AuthorizationError):
        wrong.authenticate()

    missing = S3Store(server.target("no-such-bucket-abc"), credentials())
    with raises(ObjectNotFoundError):
        missing.authenticate()
    assert not missing.is_authenticated()


def test_connection_test_with_full_access(
    server: Server, store: S3Store
) -> None:
    """Everything works; the probe leaves nothing behind"""

    result = store.test()

    assert result.messages == []
    assert (result.can_list, result.can_read, result.can_write) == (
        True,
        True,
        True,
    )
    assert result.can_delete
    assert result.conditional_writes == server.conditional_writes
    assert store.list_objects() == []
    assert list(store.client.list_objects()) == []


def test_connection_test_read_only(
    server: Server, bucket: str, sample: Path
) -> None:
    """A user that may only list and read can not write"""

    if not server.has_reader:
        skip("this server has no read-only user")
    S3Store(server.target(bucket), credentials()).upload(
        sample, "a.hdf5", INDEX
    )
    store = S3Store(server.target(bucket), reader_credentials())

    result = store.test()

    assert (result.can_list, result.can_read) == (True, True)
    assert not result.can_write
    assert result.messages
    assert store.capabilities.can_read
    assert not store.capabilities.can_write
    with raises(AuthorizationError):
        store.upload(sample, "b.hdf5", INDEX)
    target = sample.parent / "read.bin"
    store.download("a.hdf5", target)
    assert target.read_bytes() == sample.read_bytes()


def test_connection_test_unreachable(tmp_path: Path) -> None:
    """The test reports instead of raising"""

    from icoremote.s3.client import S3Target  # noqa: PLC0415

    store = S3Store(
        S3Target("http://127.0.0.1:1", "b", timeout=(1, 1)), credentials()
    )

    result = store.test()

    assert not (result.can_list or result.can_read or result.can_write)
    assert any("Listing" in message for message in result.messages)
    assert json.dumps(result.messages)
