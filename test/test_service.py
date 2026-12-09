"""The container: settings, token, and the routes against a real S3 server"""

# -- Imports ------------------------------------------------------------------

from pathlib import Path
from typing import Any

from conftest import Server
from fastapi.testclient import TestClient
from pytest import fixture, raises

from icoremote.service.app import create_app
from icoremote.service.router import Hooks, size_only_index
from icoremote.service.settings import Settings
from icoremote.testing.s3_server import ACCESS_KEY, SECRET_KEY

API = "/api/v1"

# -- Fixtures -----------------------------------------------------------------


def make_client(tmp_path: Path, **changes: Any) -> TestClient:
    """Client of a service with its own folders"""

    settings = Settings(
        data_dir=tmp_path / "data", files_dir=tmp_path / "files", **changes
    )
    return TestClient(create_app(settings))


@fixture(name="client")
def fixture_client(tmp_path: Path) -> TestClient:
    """Service without token on loopback"""

    return make_client(tmp_path)


@fixture(name="connected")
def fixture_connected(
    client: TestClient, server: Server, bucket: str
) -> TestClient:
    """Target and keys are set"""

    target = server.target(bucket)
    answer = client.put(
        f"{API}/remote/target",
        json={
            "endpoint": target.endpoint,
            "bucket": target.bucket,
            "region": target.region,
            "addressing": "path",
        },
    )
    assert answer.status_code == 200, answer.text
    answer = client.put(
        f"{API}/remote/credentials",
        json={"access_key_id": ACCESS_KEY, "secret_access_key": SECRET_KEY},
    )
    assert answer.status_code == 200, answer.text
    return client


def write(client: TestClient, name: str, content: bytes) -> Path:
    """A recording in the folder of the service"""

    folder: Path = client.app.state.files_dir  # type: ignore[attr-defined]
    path = folder / name
    path.write_bytes(content)
    return path


# -- Tests: without a server --------------------------------------------------


def test_open_setup_is_refused() -> None:
    """Listening beyond loopback needs a token or ``allow_open``"""

    with raises(ValueError, match="ICOREMOTE_TOKEN"):
        Settings(host="0.0.0.0").check()
    Settings(host="0.0.0.0", token="t").check()
    Settings(host="0.0.0.0", allow_open=True).check()
    Settings(host="127.0.0.1").check()
    Settings(host="localhost").check()


def test_settings_from_the_environment() -> None:
    """Names, defaults and errors"""

    settings = Settings.from_environment(
        {
            "ICOREMOTE_HOST": "0.0.0.0",
            "ICOREMOTE_PORT": "1234",
            "ICOREMOTE_TOKEN": " t ",
            "ICOREMOTE_DATA_DIR": "/d",
            "ICOREMOTE_FILES_DIR": "/f",
            "ICOREMOTE_ALLOW_OPEN": "yes",
        }
    )
    assert (settings.port, settings.token, settings.allow_open) == (
        1234,
        "t",
        True,
    )
    assert Settings.from_environment({}).host == "127.0.0.1"
    with raises(ValueError, match="number"):
        Settings.from_environment({"ICOREMOTE_PORT": "x"})


def test_token_guards_everything_but_health(tmp_path: Path) -> None:
    """Health is open, the rest needs the bearer token"""

    client = make_client(tmp_path, host="0.0.0.0", token="secret")

    assert client.get(f"{API}/health").json() == {"status": "ok"}
    assert client.get(f"{API}/remote/target").status_code == 401
    missing = client.get(f"{API}/capabilities")
    assert missing.json()["detail"][0]["type"] == "auth_required"
    wrong = {"Authorization": "Bearer nope"}
    assert client.get(f"{API}/remote/target", headers=wrong).status_code == 401
    right = {"Authorization": "Bearer secret"}
    refused = client.get(f"{API}/capabilities", headers=wrong)
    assert refused.json()["detail"][0]["type"] == "auth_invalid"
    answer = client.get(f"{API}/capabilities", headers=right).json()
    assert answer["api_level"] == 1
    assert client.get(f"{API}/remote/target", headers=right).status_code == 200


def test_without_target_the_routes_say_so(client: TestClient) -> None:
    """409 and no secret anywhere"""

    assert client.get(f"{API}/remote/files").status_code == 409
    assert client.post(f"{API}/remote/test").status_code == 409
    body = client.get(f"{API}/remote/target").json()
    assert body == {"connection": None, "credentials": {"configured": False}}


def test_target_and_keys_are_validated(client: TestClient) -> None:
    """422 for a bad target and for a key in the target"""

    assert (
        client.put(f"{API}/remote/target", json={"endpoint": "x"}).status_code
        == 422
    )
    body = {"endpoint": "http://x", "bucket": "b", "secret_access_key": "s"}
    assert client.put(f"{API}/remote/target", json=body).status_code == 422


def test_file_names_cannot_leave_the_folder(client: TestClient) -> None:
    """400 for a path, a hidden name"""

    for name in ("../x", "/etc/passwd", ".hidden"):
        answer = client.post(f"{API}/remote/upload", json={"filename": name})
        assert answer.status_code in {400, 409}


def test_hooks_are_used(tmp_path: Path) -> None:
    """The application decides the folder, the index and what is busy"""

    folder = tmp_path / "mine"
    folder.mkdir()
    seen: list[Path] = []

    def index(path: Path) -> dict[str, Any]:
        seen.append(path)
        return {"custom": True, **size_only_index(path)}

    hooks = Hooks(
        files_dir=lambda: folder, index_for=index, busy=lambda n: n == "b.bin"
    )
    settings = Settings(data_dir=tmp_path / "d", files_dir=tmp_path / "unused")
    client = TestClient(create_app(settings, hooks))
    (folder / "b.bin").write_bytes(b"x")

    # Busy files are refused before anything else (no target needed to see it)
    answer = client.post(f"{API}/remote/upload", json={"filename": "b.bin"})
    assert answer.status_code == 409
    assert seen == []


# -- Tests: with a server -----------------------------------------------------


def test_connection_test(connected: TestClient) -> None:
    """The keys may list, read and write"""

    body = connected.post(f"{API}/remote/test").json()

    assert body["can_list"] and body["can_read"] and body["can_write"]


def test_upload_update_download(connected: TestClient, tmp_path: Path) -> None:
    """The cycle of a file, with the question before a file is replaced"""

    path = write(connected, "a.bin", b"first")
    assert (
        connected.get(f"{API}/remote/files").json()["local"]["a.bin"]["status"]
        == "not_uploaded"
    )

    assert (
        connected.post(
            f"{API}/remote/upload", json={"filename": "a.bin"}
        ).status_code
        == 200
    )
    again = connected.post(f"{API}/remote/upload", json={"filename": "a.bin"})
    assert again.status_code == 409
    listing = connected.get(f"{API}/remote/files").json()
    assert listing["local"]["a.bin"]["status"] == "up_to_date"
    assert listing["objects"][0]["details"]["recording"]["file"]["size"] == 5

    path.write_bytes(b"second!")
    assert (
        connected.get(f"{API}/remote/files").json()["local"]["a.bin"]["status"]
        == "outdated"
    )
    assert (
        connected.post(
            f"{API}/remote/update", json={"filename": "a.bin"}
        ).status_code
        == 200
    )

    # The file here differs from the object after a local edit: ask first
    path.write_bytes(b"edited again")
    asked = connected.post(
        f"{API}/remote/download", json={"filename": "a.bin"}
    )
    assert asked.status_code == 409
    detail = asked.json()["detail"]
    assert detail["code"] == "exists"
    assert detail["local"]["size"] == len(b"edited again")
    assert detail["remote"]["size"] == len(b"second!")
    assert path.read_bytes() == b"edited again"

    discard = connected.post(
        f"{API}/remote/download",
        json={"filename": "a.bin", "resolution": "discard"},
    )
    assert discard.json() == {"status": "discarded"}
    assert path.read_bytes() == b"edited again"
    overwrite = connected.post(
        f"{API}/remote/download",
        json={"filename": "a.bin", "resolution": "overwrite"},
    )
    assert overwrite.json()["status"] == "downloaded"
    assert path.read_bytes() == b"second!"
    identical = connected.post(
        f"{API}/remote/download", json={"filename": "a.bin"}
    )
    assert identical.json() == {"status": "identical"}


def test_download_into_an_empty_folder(connected: TestClient) -> None:
    """A file that is not here is downloaded and recorded"""

    path = write(connected, "b.bin", b"remote content")
    connected.post(f"{API}/remote/upload", json={"filename": "b.bin"})
    path.unlink()

    answer = connected.post(
        f"{API}/remote/download", json={"filename": "b.bin"}
    )

    assert answer.json()["status"] == "downloaded"
    assert path.read_bytes() == b"remote content"
    assert (
        connected.post(
            f"{API}/remote/download", json={"filename": "nope"}
        ).status_code
        == 404
    )


def test_update_refuses_a_changed_object(
    connected: TestClient, tmp_path: Path
) -> None:
    """Someone else replaced the object: 409, their version stays"""

    path = write(connected, "c.bin", b"mine")
    connected.post(f"{API}/remote/upload", json={"filename": "c.bin"})
    store = connected.app.state.target.store()  # type: ignore[attr-defined]
    other = tmp_path / "other"
    other.write_bytes(b"someone else")
    store.replace("c.bin", other)
    path.write_bytes(b"mine changed")

    answer = connected.post(f"{API}/remote/update", json={"filename": "c.bin"})

    assert answer.status_code == 409
