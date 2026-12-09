"""Real S3 servers for the contract tests

The tests of the S3 backend run against real implementations of the API in
Docker containers (RustFS and SeaweedFS), not against a mock: they are the
oracle for the signatures, the multipart upload and the XML. Without Docker
(or with ``ICOREMOTE_NO_DOCKER=1``) these tests are skipped.
"""

# -- Imports ------------------------------------------------------------------

import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import requests
from pytest import FixtureRequest, fixture, skip

from icoremote.s3.client import S3Client, S3Credentials, S3Target
from icoremote.s3.store import S3Store

# -- Constants ----------------------------------------------------------------

ACCESS_KEY = "icoremote-test-access"
SECRET_KEY = "icoremote-test-secret-key"
READER_KEY = "icoremote-reader-access"
READER_SECRET = "icoremote-reader-secret-key"


@dataclass(frozen=True)
class Server:
    """A running S3 server"""

    name: str
    endpoint: str
    has_reader: bool = False
    """The server also has a user that may only list and read"""

    def target(self, bucket: str, **options) -> S3Target:
        """Target in a bucket of this server"""

        return S3Target(endpoint=self.endpoint, bucket=bucket, **options)

    def client(self, bucket: str, **options) -> S3Client:
        """Client of a bucket of this server"""

        return S3Client(self.target(bucket, **options), credentials())


def credentials() -> S3Credentials:
    """Access key of the test servers"""

    return S3Credentials(ACCESS_KEY, SECRET_KEY)


def reader_credentials() -> S3Credentials:
    """Access key of the user that may only list and read (SeaweedFS)"""

    return S3Credentials(READER_KEY, READER_SECRET)


# -- Helpers ------------------------------------------------------------------


def free_port() -> int:
    """A free TCP port on localhost"""

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def docker_available() -> bool:
    """``True`` if containers can be started"""

    if os.environ.get("ICOREMOTE_NO_DOCKER") or shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "info"], capture_output=True, check=False, timeout=30
        ).returncode
        == 0
    )


def wait_for(endpoint: str, seconds: float = 60) -> None:
    """Wait until the server answers HTTP"""

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            requests.get(endpoint, timeout=2)
            return
        except requests.exceptions.RequestException:
            time.sleep(0.5)
    raise TimeoutError(f"{endpoint} does not answer")


def start(arguments: list[str], port: int) -> str:
    """Start a container and return its ID"""

    result = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "-p",
            f"127.0.0.1:{port}:{arguments[0]}",
            *arguments[1:],
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout.strip()


# -- Fixtures -----------------------------------------------------------------


@fixture(scope="session", params=["rustfs", "seaweedfs"])
def server(request: FixtureRequest, tmp_path_factory) -> Iterator[Server]:
    """Each real S3 server in turn"""

    if not docker_available():
        skip("Docker is not available")
    port = free_port()
    if request.param == "rustfs":
        container = start(
            [
                "9000",
                "-e",
                f"RUSTFS_ACCESS_KEY={ACCESS_KEY}",
                "-e",
                f"RUSTFS_SECRET_KEY={SECRET_KEY}",
                "rustfs/rustfs",
            ],
            port,
        )
    else:
        config = tmp_path_factory.mktemp("seaweedfs") / "s3.json"
        config.write_text(
            json.dumps(
                {
                    "identities": [
                        {
                            "name": "test",
                            "credentials": [
                                {
                                    "accessKey": ACCESS_KEY,
                                    "secretKey": SECRET_KEY,
                                }
                            ],
                            "actions": ["Admin", "Read", "Write", "List"],
                        },
                        {
                            "name": "reader",
                            "credentials": [
                                {
                                    "accessKey": READER_KEY,
                                    "secretKey": READER_SECRET,
                                }
                            ],
                            "actions": ["Read", "List"],
                        },
                    ]
                }
            )
        )
        container = start(
            [
                "8333",
                "-v",
                f"{config}:/cfg/s3.json:ro",
                "chrislusf/seaweedfs",
                "server",
                "-s3",
                "-s3.config=/cfg/s3.json",
                "-dir=/data",
                "-volume.max=0",
                "-master.volumeSizeLimitMB=64",
            ],
            port,
        )
    endpoint = f"http://127.0.0.1:{port}"
    try:
        wait_for(endpoint)
        time.sleep(3 if request.param == "seaweedfs" else 1)
        yield Server(
            request.param, endpoint, has_reader=request.param == "seaweedfs"
        )
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container],
            capture_output=True,
            check=False,
            timeout=60,
        )


@fixture(name="bucket")
def fixture_bucket(server: Server) -> str:
    """A new empty bucket on the server"""

    name = f"test-{uuid.uuid4().hex[:12]}"
    client = server.client(name)
    deadline = time.monotonic() + 30
    while True:
        try:
            client._request("PUT")
            return name
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


@fixture(name="client")
def fixture_client(server: Server, bucket: str) -> Iterator[S3Client]:
    """Client of a new bucket"""

    client = server.client(bucket)
    yield client
    client.close()


@fixture(name="sample")
def fixture_sample(tmp_path: Path) -> Path:
    """A file of 1.5 MiB with random content"""

    path = tmp_path / "sample.bin"
    path.write_bytes(os.urandom(3 * 2**19))
    return path


@fixture(name="store")
def fixture_store(server: Server, bucket: str) -> Iterator[S3Store]:
    """Store in a new bucket"""

    store = S3Store(server.target(bucket), credentials())
    yield store
    store.revoke_auth()
