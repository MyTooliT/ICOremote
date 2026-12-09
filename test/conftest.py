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
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import requests
from pytest import FixtureRequest, fixture, skip

from icoremote.s3.client import S3Client, S3Credentials, S3Target
from icoremote.s3.store import S3Store

# -- Constants ----------------------------------------------------------------

ACCESS_KEY = "GK0123456789abcdef01234567"
SECRET_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
READER_KEY = "GKfedcba9876543210fedcba98"
READER_SECRET = (
    "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
)


@dataclass(frozen=True)
class Server:
    """A running S3 server"""

    name: str
    endpoint: str
    has_reader: bool = False
    """The server also has a user that may only list and read"""
    region: str = "us-east-1"
    conditional_writes: bool = True
    """The server refuses a write whose condition (``If-None-Match``) does not
    hold; Garage ignores it"""
    grant_reader: Callable[[str], None] | None = field(
        default=None, compare=False
    )
    """Called with the name of every new bucket: lets the reader read it"""

    def target(self, bucket: str, **options) -> S3Target:
        """Target in a bucket of this server"""

        options.setdefault("region", self.region)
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


def garage(container: str, *arguments: str) -> str:
    """Run the ``garage`` command line tool in the container"""

    return subprocess.run(
        ["docker", "exec", container, "/garage", *arguments],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout


GARAGE_CONFIG = """\
metadata_dir = "/tmp/meta"
data_dir = "/tmp/data"
db_engine = "sqlite"
replication_factor = 1
rpc_bind_addr = "127.0.0.1:3901"
rpc_public_addr = "127.0.0.1:3901"
rpc_secret = "1799bccfd7411eddcf9ebd316bc1f5287ad12a68094e1c6ac968008bd4ce1e0d"

[s3_api]
s3_region = "garage"
api_bind_addr = "0.0.0.0:3900"
"""


def set_up_garage(container: str) -> Callable[[str], None]:
    """Give a new Garage node its layout and the two users

    The test user may create buckets (and owns what it creates); the reader
    is allowed per bucket by the returned function.
    """

    deadline = time.monotonic() + 60
    node = ""
    while not node:
        try:
            status = garage(container, "status")
            node = next(
                (w for w in status.split() if len(w) == 16 and w.isalnum()),
                "",
            )
        except subprocess.CalledProcessError:
            pass
        if not node:
            if time.monotonic() > deadline:
                raise TimeoutError("Garage does not start")
            time.sleep(1)
    garage(container, "layout", "assign", "-z", "dc1", "-c", "1G", node)
    garage(container, "layout", "apply", "--version", "1")
    garage(
        container,
        "key",
        "import",
        "--yes",
        "-n",
        "test",
        ACCESS_KEY,
        SECRET_KEY,
    )
    garage(container, "key", "allow", "--create-bucket", ACCESS_KEY)
    garage(
        container,
        "key",
        "import",
        "--yes",
        "-n",
        "reader",
        READER_KEY,
        READER_SECRET,
    )

    def grant(bucket: str) -> None:
        # A bucket made through the S3 API is a local alias of the key that
        # made it, so it is found by its ID
        line = next(
            line
            for line in garage(container, "bucket", "list").splitlines()
            if line.endswith(f":{bucket}")
        )
        identifier = line.split()[0]
        # The reader does not see the local alias of the other key: give the
        # bucket a global name
        garage(container, "bucket", "alias", identifier, bucket)
        garage(
            container,
            "bucket",
            "allow",
            "--read",
            identifier,
            "--key",
            READER_KEY,
        )

    return grant


# -- Fixtures -----------------------------------------------------------------


@fixture(scope="session", params=["rustfs", "seaweedfs", "garage"])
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
    elif request.param == "garage":
        config = tmp_path_factory.mktemp("garage") / "garage.toml"
        config.write_text(GARAGE_CONFIG)
        container = start(
            [
                "3900",
                "-v",
                f"{config}:/etc/garage.toml:ro",
                "dxflrs/garage:v2.6.0",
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
        if request.param == "garage":
            yield Server(
                request.param,
                endpoint,
                has_reader=True,
                region="garage",
                conditional_writes=False,
                grant_reader=set_up_garage(container),
            )
        else:
            time.sleep(3 if request.param == "seaweedfs" else 1)
            yield Server(
                request.param,
                endpoint,
                has_reader=request.param == "seaweedfs",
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
            break
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
    if server.grant_reader:
        server.grant_reader(name)
    return name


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
