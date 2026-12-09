"""The S3 backend: recordings in a bucket, each with an index object

Layout below the prefix of the target::

    <name>                    the recording
    .index/<name>.json        what the application knows about it (the index
                              of ICOschema), its size and its SHA-256

The data is written before the index, so an index never lists a recording
that is not there. The index holds the SHA-256 of the data: that is how a
change is found (the ETag of an object is not its MD5 for multipart uploads
or encrypted objects) and how a download is checked.
"""

# -- Imports ------------------------------------------------------------------

import dataclasses
import json
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any

from icoremote.errors import (
    ConflictError,
    ObjectNotFoundError,
    RemoteError,
)
from icoremote.s3.client import (
    S3Client,
    S3Credentials,
    S3Object,
    S3Target,
    file_sha256,
)
from icoremote.store import Capabilities, RemoteObject

logger = logging.getLogger(__name__)

# -- Constants ----------------------------------------------------------------

INDEX_FOLDER = ".index"
PROBE_FOLDER = ".icoremote-probe"
INDEX_VERSION = 1
MAX_INDEX_BYTES = 1024 * 1024

# -- Classes ------------------------------------------------------------------


@dataclass(frozen=True)
class ConnectionTest:
    """Result of ``S3Store.test``: what the credentials are allowed to do"""

    can_list: bool = False
    can_read: bool = False
    can_write: bool = False
    can_delete: bool = False
    conditional_writes: bool = False
    """The server refuses a write whose condition does not hold (``If-Match``,
    ``If-None-Match``). Without it an update cannot detect a change that
    happened in between."""
    messages: list[str] = field(default_factory=list)
    """Why something is not possible"""


class S3Store:
    """A bucket (below a prefix) as a remote target"""

    def __init__(self, target: S3Target, credentials: S3Credentials) -> None:
        self.target = target
        self.client = S3Client(target, credentials)
        self._authenticated = False
        self._tested: ConnectionTest | None = None
        self._index_cache: dict[str, tuple[str | None, dict[str, Any]]] = {}

    # -- Names ----------------------------------------------------------------

    def _key(self, name: str) -> str:
        return self.target.key(name)

    def _index_key(self, name: str) -> str:
        return self.target.key(f"{INDEX_FOLDER}/{name}.json")

    def _name_of(self, key: str) -> str:
        prefix = self.target.key("")
        return key.removeprefix(prefix)

    # -- Interface of RemoteStore ---------------------------------------------

    @property
    def capabilities(self) -> Capabilities:
        """What this target can do (after ``test``: what the credentials can
        do)"""

        tested = self._tested
        return Capabilities(
            can_list=tested.can_list if tested else True,
            can_read=tested.can_read if tested else True,
            can_write=tested.can_write if tested else True,
            metadata_index=True,
            virtual_groups=False,
            async_status=False,
        )

    def authenticate(self) -> None:
        """Check the bucket and the credentials (S3 has no login)"""

        self.client.head_bucket()
        self._authenticated = True

    def is_authenticated(self) -> bool:
        """``True`` after ``authenticate`` worked"""

        return self._authenticated

    def revoke_auth(self) -> None:
        """Forget the check and close the connections"""

        self._authenticated = False
        self._tested = None
        self.client.close()

    def list_objects(self) -> list[RemoteObject]:
        """The recordings of the target (not the index objects)"""

        prefix = self.target.key("")
        objects = []
        for item in self.client.list_objects(prefix):
            name = self._name_of(item.key)
            if name.startswith((INDEX_FOLDER + "/", PROBE_FOLDER + "/")):
                continue
            objects.append(_remote_object(name, item))
        return objects

    def list_with_index(self) -> list[RemoteObject]:
        """The recordings with the hash and the index of each

        ``details["sha256"]`` and ``details["recording"]`` come from the
        index object, if it describes the object as it is now (its ETag is
        the one of the object: another writer may have replaced the data
        since).
        """

        indexes = self.list_indexes()
        objects = []
        for item in self.list_objects():
            index = indexes.get(item.name)
            details: dict[str, Any] = {}
            if index and index.get("etag") == item.etag:
                details = {
                    "sha256": index.get("sha256"),
                    "recording": index.get("recording"),
                }
            objects.append(dataclasses.replace(item, details=details))
        return objects

    def upload(
        self,
        path: str | os.PathLike[str],
        name: str,
        metadata: dict[str, Any],
        *,
        virtual_group: str | None = None,
    ) -> RemoteObject:
        """Upload a new recording and its index

        Raises ``ConflictError`` if the object exists. The store looks first
        (not atomic); a server that supports conditional writes also refuses
        the write itself, so two uploads at the same time cannot both win.
        """

        try:
            self.client.head_object(self._key(name))
        except ObjectNotFoundError:
            pass
        else:
            raise ConflictError(f"{name} exists already")
        return self._put(path, name, metadata, if_none_match=True)

    def replace(
        self,
        remote_id: str,
        path: str | os.PathLike[str],
        metadata: dict[str, Any] | None = None,
        *,
        expected_etag: str | None = None,
    ) -> RemoteObject:
        """Replace a recording and its index

        With ``expected_etag`` the write only happens if the object still has
        that ETag (``ConflictError`` otherwise). The store looks first (not
        atomic); a server that supports conditional writes also refuses the
        write itself. Without ``metadata`` the index keeps what it had.
        """

        if expected_etag is not None:
            try:
                current = self.client.head_object(self._key(remote_id)).etag
            except ObjectNotFoundError as error:
                raise ConflictError(f"{remote_id} was deleted") from error
            if current != expected_etag:
                raise ConflictError(f"{remote_id} changed on the server")

        if metadata is None:
            old = self.get_index(remote_id)
            metadata = old.get("recording", {}) if old else {}
        return self._put(path, remote_id, metadata, if_match=expected_etag)

    def download(
        self,
        remote_id: str,
        destination: str | os.PathLike[str],
        *,
        verify: bool = True,
    ) -> None:
        """Download a recording into ``destination``

        The file is replaced only when the download is complete and, if the
        object has a SHA-256 (``verify``), when that matches.
        """

        key = self._key(remote_id)
        expected = None
        if verify:
            expected = self.client.head_object(key).metadata.get("sha256")
        self.client.download(key, destination, expected_sha256=expected)

    # -- Index ----------------------------------------------------------------

    def get_index(self, remote_id: str) -> dict[str, Any] | None:
        """The index document of a recording, ``None`` if it has none"""

        try:
            content = self.client.get_bytes(
                self._index_key(remote_id), MAX_INDEX_BYTES
            )
        except ObjectNotFoundError:
            return None
        return json.loads(content)  # type: ignore[no-any-return]

    def list_indexes(self) -> dict[str, dict[str, Any]]:
        """The index documents of all recordings, by name

        Only the documents that changed since the last call are fetched (the
        listing gives their ETags).
        """

        prefix = self.target.key(f"{INDEX_FOLDER}/")
        found: dict[str, dict[str, Any]] = {}
        seen = set()
        for item in self.client.list_objects(prefix):
            seen.add(item.key)
            cached = self._index_cache.get(item.key)
            if cached is None or cached[0] != item.etag:
                try:
                    content = self.client.get_bytes(item.key, MAX_INDEX_BYTES)
                    cached = (item.etag, json.loads(content))
                except (ObjectNotFoundError, ValueError) as error:
                    logger.warning(
                        "Index %s is not usable: %s", item.key, error
                    )
                    continue
                self._index_cache[item.key] = cached
            name = item.key.removeprefix(prefix).removesuffix(".json")
            found[name] = cached[1]
        for key in set(self._index_cache) - seen:
            del self._index_cache[key]
        return found

    def _put(
        self,
        path: str | os.PathLike[str],
        name: str,
        metadata: dict[str, Any],
        *,
        if_match: str | None = None,
        if_none_match: bool = False,
    ) -> RemoteObject:
        path = Path(path)
        sha256 = file_sha256(path)
        size = path.stat().st_size
        etag = self.client.upload_file(
            self._key(name),
            path,
            sha256=sha256,
            metadata={"sha256": sha256},
            if_match=if_match,
            if_none_match=if_none_match,
        )
        document = {
            "index_version": INDEX_VERSION,
            "name": name,
            "size": size,
            "sha256": sha256,
            "etag": etag,
            "uploaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "recording": metadata,
        }
        self.client.put_bytes(
            self._index_key(name),
            json.dumps(document, ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
        )
        return RemoteObject(
            remote_id=name,
            name=name,
            size=size,
            etag=etag,
            details={"sha256": sha256},
        )

    # -- Connection test ------------------------------------------------------

    def test(self) -> ConnectionTest:
        """Find out what the credentials can do

        Lists, writes and reads back a small probe object, deletes it, and
        tries a conditional write. Never raises: what fails is reported in
        ``messages``.
        """

        messages: list[str] = []
        first: list[S3Object] = []
        listed = _attempt(
            messages,
            "Listing",
            lambda: first.extend(
                islice(self.client.list_objects(self.target.key("")), 1)
            ),
        )
        key = self.target.key(f"{PROBE_FOLDER}/{uuid.uuid4().hex}")
        written = _attempt(
            messages,
            "Writing",
            lambda: self.client.put_bytes(key, b"icoremote"),
        )
        readable = conditional = deleted = False
        if written:
            readable = _attempt(
                messages, "Reading", lambda: self.client.get_bytes(key)
            )
            conditional = self._refuses_condition(key, messages)
            deleted = _attempt(
                messages, "Deleting", lambda: self.client.delete_object(key)
            )
        elif first:
            # Without write access: read an object that is there
            readable = _attempt(
                messages,
                "Reading",
                lambda: self.client.get_bytes(first[0].key, 1),
            ) or _attempt(
                [], "", lambda: self.client.head_object(first[0].key)
            )

        result = ConnectionTest(
            can_list=listed,
            can_read=readable,
            can_write=written,
            can_delete=deleted,
            conditional_writes=conditional,
            messages=messages,
        )
        self._tested = result
        return result

    def _refuses_condition(self, key: str, messages: list[str]) -> bool:
        """``True`` if writing over an existing object with
        ``If-None-Match: *`` is refused"""

        try:
            self.client.put_bytes(key, b"again", if_none_match=True)
        except ConflictError:
            return True
        except RemoteError as error:
            messages.append(f"Conditional write: {error}")
        return False


# -- Functions ----------------------------------------------------------------


def _attempt(
    messages: list[str], label: str, action: Callable[[], object]
) -> bool:
    """Run ``action``; ``False`` and a message if the remote refuses it"""

    try:
        action()
    except RemoteError as error:
        messages.append(f"{label}: {error}")
        return False
    return True


def _remote_object(name: str, item: S3Object) -> RemoteObject:
    return RemoteObject(
        remote_id=name,
        name=name,
        size=item.size,
        last_modified=item.last_modified,
        etag=item.etag,
    )
