"""Fixtures: real S3 servers (see ``icoremote.testing.s3_server``)"""

# -- Imports ------------------------------------------------------------------

import os
from collections.abc import Iterator
from pathlib import Path

from pytest import FixtureRequest, fixture, skip

from icoremote.s3.client import S3Client
from icoremote.s3.store import S3Store
from icoremote.testing.s3_server import (
    SERVERS,
    Server,
    credentials,
    docker_available,
    new_bucket,
    reader_credentials,
    running_server,
)

__all__ = ["Server", "credentials", "reader_credentials"]

# -- Fixtures -----------------------------------------------------------------


@fixture(scope="session", params=SERVERS)
def server(request: FixtureRequest, tmp_path_factory) -> Iterator[Server]:
    """Each real S3 server in turn"""

    if not docker_available():
        skip("Docker is not available")
    with running_server(
        request.param, tmp_path_factory.mktemp(request.param)
    ) as running:
        yield running


@fixture(name="bucket")
def fixture_bucket(server: Server) -> str:
    """A new empty bucket on the server"""

    return new_bucket(server)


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
