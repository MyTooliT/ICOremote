"""The Trident backend through the ``RemoteStore`` interface

The methods of the interface must send exactly what the old methods send.
"""

# -- Imports ------------------------------------------------------------------

import json
from collections.abc import Iterator
from pathlib import Path

import requests
from pytest import fixture, raises

from icoremote import Capabilities, RemoteStore
from icoremote.testing.fake_trident import BASE_PATH, FakeTrident
from icoremote.trident import (
    AuthorizationError,
    FileUploadDetails,
    PresignError,
    StorageClient,
    validate_presign_url,
)

# -- Fixtures -----------------------------------------------------------------


@fixture(name="fake")
def fixture_fake() -> Iterator[FakeTrident]:
    """Running fake Trident server"""

    fake = FakeTrident()
    fake.start()
    yield fake
    fake.stop()


def make_client(fake: FakeTrident) -> StorageClient:
    """Client for the fake server"""

    return StorageClient(
        f"http://{fake.domain}/{BASE_PATH}", "user", "secret", fake.domain
    )


def remote_object(identifier: int, name: str) -> dict:
    """Object as Trident lists it"""

    return {
        "id": identifier,
        "bucket": "common",
        "objectname": name,
        "name": name,
        "description": None,
        "metadata": {},
        "created_at": "2026-01-01T00:00:00Z",
        "s3_lastmodified": "2026-01-02T00:00:00Z",
        "s3_size": 7,
        "origin": "api",
        "author": "user",
        "type": "file",
        "etag": "abc",
        "last_status": "available",
        "last_status_time": "2026-01-01T00:00:00Z",
        "secrets_count": 0,
        "access_total_count": 0,
        "access_week_count": 0,
        "last_access_time": None,
        "active_offerings_count": 0,
        "virtual_group": None,
    }


# -- Tests --------------------------------------------------------------------


def test_client_is_a_remote_store(fake: FakeTrident) -> None:
    """The client implements the interface"""

    assert isinstance(make_client(fake), RemoteStore)


def test_capabilities(fake: FakeTrident) -> None:
    """Trident lists, uploads and has an index, but no download yet"""

    assert make_client(fake).capabilities == Capabilities(
        can_list=True,
        can_read=False,
        can_write=True,
        metadata_index=True,
        virtual_groups=True,
        async_status=True,
    )


def test_list_objects(fake: FakeTrident) -> None:
    """Objects are listed independent of the backend"""

    fake.list_payload = {
        "files": [remote_object(4, "a.hdf5")],
        "total": 1,
        "page": 1,
        "size": 1,
    }
    store = make_client(fake)
    store.authenticate()

    objects = store.list_objects()

    assert [
        (o.remote_id, o.name, o.size, o.etag, o.status) for o in objects
    ] == [("4", "a.hdf5", 7, "abc", "available")]
    assert objects[0].last_modified == "2026-01-02T00:00:00Z"
    assert objects[0].details["bucket"] == "common"


def transcript_of(operation, path: Path) -> list[dict]:
    """Requests that ``operation(client)`` sends to a fresh fake server

    Every call has its own server, so that the tokens it hands out start
    again with the first one.
    """

    fake = FakeTrident()
    fake.start()
    try:
        client = make_client(fake)
        client.authenticate()
        fake.requests.clear()
        operation(client)
        return fake.transcript((path,))
    finally:
        fake.stop()


def test_upload_sends_what_upload_file_sends(tmp_path: Path) -> None:
    """``upload`` and ``upload_file`` send the same requests"""

    path = tmp_path / "file.hdf5"
    path.write_bytes(b"content")
    metadata = {"attributes": {"pre_metadata": {"profile": "p"}}}

    old = transcript_of(
        lambda client: client.upload_file(
            path,
            FileUploadDetails(
                key="file.hdf5",
                name="file.hdf5",
                metadata=metadata,
                virtual_group="root/p",
            ),
        ),
        path,
    )
    new = transcript_of(
        lambda client: client.upload(
            path, "file.hdf5", metadata, virtual_group="root/p"
        ),
        path,
    )

    assert new == old
    assert [entry["method"] for entry in old] == ["POST", "POST", "PUT"]
    assert json.loads(old[1]["raw"])["virtual_group"] == "root/p"


def test_replace_sends_what_update_file_sends(tmp_path: Path) -> None:
    """``replace`` and ``update_file`` send the same requests"""

    path = tmp_path / "file.hdf5"
    path.write_bytes(b"content")

    old = transcript_of(lambda client: client.update_file(9, path), path)
    new = transcript_of(lambda client: client.replace("9", path), path)

    assert new == old
    assert [entry["method"] for entry in old] == ["POST", "GET", "PUT"]


def test_download_is_not_available(fake: FakeTrident, tmp_path: Path) -> None:
    """Trident has no download yet"""

    with raises(NotImplementedError):
        make_client(fake).download("1", tmp_path / "file.hdf5")


def test_validate_presign_url_rejects_errors() -> None:
    """A failed answer or an empty URL is a ``PresignError``"""

    failed = requests.Response()
    failed.status_code = 500
    with raises(PresignError):
        validate_presign_url(failed)

    empty = requests.Response()
    empty.status_code = 200
    empty._content = b'{"presignedUrl": ""}'
    with raises(PresignError):
        validate_presign_url(empty)

    good = requests.Response()
    good.status_code = 200
    good._content = b'{"presignedUrl": "https://x/y"}'
    assert validate_presign_url(good) == "https://x/y"


def test_refresh_sends_the_refresh_request(fake: FakeTrident) -> None:
    """``refresh`` called a method that does not exist"""

    client = make_client(fake)
    client.authenticate()
    fake.requests.clear()

    client.refresh()

    assert [(r["method"], r["path"]) for r in fake.requests] == [
        ("POST", f"/{BASE_PATH}/auth/refresh")
    ]


def test_presigned_url_is_logged_without_its_query(caplog) -> None:
    """the query string of the URL is a credential"""

    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps(
        {"presignedUrl": "http://s3.example/obj?signature=secret&x=1"}
    ).encode()

    with caplog.at_level("INFO"):
        url = validate_presign_url(response)

    assert url == "http://s3.example/obj?signature=secret&x=1"
    assert "http://s3.example/obj" in caplog.text
    assert "secret" not in caplog.text


def test_login_error_is_the_exported_class(fake: FakeTrident) -> None:
    """one set of error classes (the client defined its own, so
    ``except AuthorizationError`` never caught what the connection raised)"""

    fake.login_status = 401

    with raises(AuthorizationError):
        make_client(fake).authenticate()


def test_file_put_has_a_timeout(
    fake: FakeTrident, tmp_path: Path, monkeypatch
) -> None:
    """the PUT of a file (upload and update) has a timeout"""

    seen = []
    real = requests.put

    def put(*args, **kwargs):
        seen.append(kwargs.get("timeout"))
        return real(*args, **kwargs)

    monkeypatch.setattr(requests, "put", put)
    path = tmp_path / "file.bin"
    path.write_bytes(b"content")
    client = make_client(fake)

    client.upload(path, "file.bin", {})
    client.replace("7", path)

    assert seen == [(10, 300), (10, 300)]
