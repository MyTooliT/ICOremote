"""The S3 client against real S3 servers (RustFS and SeaweedFS)"""

# -- Imports ------------------------------------------------------------------

from pathlib import Path

import requests
from conftest import Server
from pytest import raises

from icoremote.errors import (
    AuthorizationError,
    ConflictError,
    HostNotFoundError,
    ObjectNotFoundError,
)
from icoremote.s3.client import (
    MIB,
    S3Client,
    S3Credentials,
    S3Target,
    file_sha256,
)

# -- Tests --------------------------------------------------------------------


def test_put_head_get(client: S3Client, sample: Path, tmp_path: Path) -> None:
    """A file survives the round trip, with its user metadata"""

    etag = client.upload_file(
        "folder/a b+c.bin",
        sample,
        metadata={"sha256": file_sha256(sample)},
    )

    info = client.head_object("folder/a b+c.bin")
    target = tmp_path / "back.bin"
    written = client.download("folder/a b+c.bin", target)

    assert etag
    assert info.size == sample.stat().st_size == written
    assert info.metadata["sha256"] == file_sha256(sample)
    assert target.read_bytes() == sample.read_bytes()


def test_small_objects(client: S3Client) -> None:
    """Small objects in memory"""

    client.put_bytes(
        "index/a.json", b'{"x": 1}', content_type="application/json"
    )

    assert client.get_bytes("index/a.json") == b'{"x": 1}'


def test_listing_with_prefix_and_pages(client: S3Client) -> None:
    """The listing follows the pages and filters by prefix"""

    for number in range(25):
        client.put_bytes(f"data/file{number:02d}.bin", b"x")
    client.put_bytes("other/file.bin", b"x")
    client.put_bytes("data/ünï cöde.bin", b"x")

    keys = [item.key for item in client.list_objects("data/")]

    assert len(keys) == 26
    assert "data/ünï cöde.bin" in keys
    assert not any(key.startswith("other") for key in keys)
    assert all(item.size == 1 for item in client.list_objects("data/"))


def test_listing_pages_are_followed(client: S3Client, monkeypatch) -> None:
    """More objects than one page hold"""

    for number in range(12):
        client.put_bytes(f"p/{number:02d}", b"x")
    original = client._request
    calls = []

    def small_pages(method, key="", **kwargs):
        if kwargs.get("query", {}).get("list-type"):
            kwargs["query"] = {**kwargs["query"], "max-keys": "5"}
        calls.append(kwargs.get("query"))
        return original(method, key, **kwargs)

    monkeypatch.setattr(client, "_request", small_pages)

    assert len(list(client.list_objects("p/"))) == 12
    assert len(calls) == 3


def test_multipart_upload(server: Server, bucket: str, tmp_path: Path) -> None:
    """A file above the threshold is uploaded in parts"""

    client = server.client(
        bucket, multipart_threshold=6 * MIB, part_size=5 * MIB
    )
    path = tmp_path / "big.bin"
    path.write_bytes(bytes(range(256)) * (12 * MIB // 256 + 1))

    etag = client.upload_file("big.bin", path)

    target = tmp_path / "big_back.bin"
    client.download("big.bin", target)
    assert etag
    assert file_sha256(target) == file_sha256(path)
    assert client.head_object("big.bin").size == path.stat().st_size


def test_failed_multipart_upload_is_aborted(
    server: Server, bucket: str, tmp_path: Path, monkeypatch
) -> None:
    """A failing part ends the upload without an object"""

    client = server.client(
        bucket, multipart_threshold=6 * MIB, part_size=5 * MIB
    )
    path = tmp_path / "big.bin"
    path.write_bytes(b"y" * (11 * MIB))

    def fail(*args, **kwargs):
        raise HostNotFoundError("connection lost")

    monkeypatch.setattr(client, "_upload_part", fail)

    with raises(HostNotFoundError):
        client.upload_file("big.bin", path)

    assert list(client.list_objects()) == []


def test_missing_object(client: S3Client, tmp_path: Path) -> None:
    """Head and download of a missing object"""

    with raises(ObjectNotFoundError):
        client.head_object("missing")
    with raises(ObjectNotFoundError):
        client.download("missing", tmp_path / "x")
    assert not (tmp_path / "x").exists()
    assert not (tmp_path / "x.part").exists()


def test_download_keeps_the_old_file_on_error(
    client: S3Client, tmp_path: Path
) -> None:
    """A failed download does not touch the destination"""

    target = tmp_path / "keep.bin"
    target.write_bytes(b"old")

    with raises(ObjectNotFoundError):
        client.download("missing", target)

    assert target.read_bytes() == b"old"


def test_wrong_secret(server: Server, bucket: str) -> None:
    """A wrong secret is an authorization error"""

    client = S3Client(
        server.target(bucket), S3Credentials("icoremote-test-access", "wrong")
    )

    with raises(AuthorizationError):
        list(client.list_objects())


def test_unknown_bucket(server: Server) -> None:
    """A bucket that does not exist"""

    with raises(ObjectNotFoundError):
        list(server.client("no-such-bucket-xyz").list_objects())


def test_unreachable_host() -> None:
    """A server that does not answer"""

    client = S3Client(
        S3Target(endpoint="http://127.0.0.1:1", bucket="b", timeout=(1, 1)),
        S3Credentials("a", "b"),
    )

    with raises(HostNotFoundError):
        list(client.list_objects())


def test_delete(client: S3Client) -> None:
    """Delete an object, also one that is not there"""

    client.put_bytes("x", b"1")

    client.delete_object("x")
    client.delete_object("x")

    assert list(client.list_objects()) == []


def test_conditional_put(client: S3Client) -> None:
    """``If-None-Match: *`` refuses to overwrite (if the server supports it)"""

    client.put_bytes("once", b"1")
    try:
        client.put_bytes("once", b"2", if_none_match=True)
    except ConflictError:
        assert client.get_bytes("once") == b"1"
    else:
        # The server ignores the condition: document it
        assert client.get_bytes("once") == b"2"


def test_virtual_host_addressing_url() -> None:
    """The URL of both addressing styles"""

    path = S3Client(
        S3Target("https://s3.example.com", "bucket"), S3Credentials("a", "b")
    )
    virtual = S3Client(
        S3Target("https://s3.example.com", "bucket", addressing="virtual"),
        S3Credentials("a", "b"),
    )

    assert path._url("a/b c") == "https://s3.example.com/bucket/a/b%20c"
    assert virtual._url("a/b c") == "https://bucket.s3.example.com/a/b%20c"
    assert requests  # imported for the type of the session


def test_docker_needs_a_linux_daemon(monkeypatch) -> None:
    """A daemon for Windows containers cannot start the Linux S3 servers"""

    import subprocess  # noqa: PLC0415

    from icoremote.testing import s3_server  # noqa: PLC0415

    def info(os_type: str):
        def run(command, **_options):
            assert command[:2] == ["docker", "info"]
            return subprocess.CompletedProcess(command, 0, os_type + "\n", "")

        return run

    monkeypatch.delenv("ICOREMOTE_NO_DOCKER", raising=False)
    monkeypatch.setattr(s3_server.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(s3_server.subprocess, "run", info("windows"))
    assert not s3_server.docker_available()
    monkeypatch.setattr(s3_server.subprocess, "run", info("linux"))
    assert s3_server.docker_available()
