"""Real S3 servers in Docker containers, for tests

Used by the tests of this package and of the applications that embed it
(ICOapi, ...): the S3 backend is tested against real implementations of the
API (RustFS, SeaweedFS and Garage), not against a mock. ``docker_available``
tells if containers can be started (``ICOREMOTE_NO_DOCKER=1`` says no on
purpose).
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
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import requests

from icoremote.s3.client import S3Client, S3Credentials, S3Target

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
    # The servers are Linux images: a daemon that runs Windows containers
    # (the Windows runners of GitHub) cannot start them
    result = subprocess.run(
        ["docker", "info", "--format", "{{.OSType}}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.returncode == 0 and result.stdout.strip() == "linux"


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


def pull(image: str) -> None:
    """Pull an image that is not there yet: a first pull can take minutes, more
    than the start of the container may"""

    subprocess.run(
        ["docker", "pull", "--quiet", image],
        capture_output=True,
        check=True,
        timeout=900,
    )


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


# -- Servers ------------------------------------------------------------------

SERVERS = ("rustfs", "seaweedfs", "garage")


@contextmanager
def running_server(kind: str, directory: Path) -> Iterator[Server]:
    """Start the S3 server ``kind`` in a container and stop it afterwards

    ``directory`` holds the configuration files that are mounted.
    """

    directory.mkdir(parents=True, exist_ok=True)
    port = free_port()
    if kind == "rustfs":
        pull("rustfs/rustfs")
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
    elif kind == "garage":
        config = directory / "garage.toml"
        config.write_text(GARAGE_CONFIG)
        pull("dxflrs/garage:v2.6.0")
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
        config = directory / "s3.json"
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
        pull("chrislusf/seaweedfs")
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
        if kind == "garage":
            yield Server(
                kind,
                endpoint,
                has_reader=True,
                region="garage",
                conditional_writes=False,
                grant_reader=set_up_garage(container),
            )
        else:
            time.sleep(3 if kind == "seaweedfs" else 1)
            yield Server(kind, endpoint, has_reader=kind == "seaweedfs")
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container],
            capture_output=True,
            check=False,
            timeout=60,
        )


def new_bucket(server: Server) -> str:
    """Create an empty bucket with a new name on the server"""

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
