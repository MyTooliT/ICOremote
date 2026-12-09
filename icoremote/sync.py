"""What is known about the files of a folder and their remote objects

``SyncRecord`` remembers, per file, what the remote object looked like when the
file was last uploaded or downloaded (ETag, SHA-256, size and modification
time of the local file), and caches the SHA-256 of local files by size and
modification time, so a file is only read again when it changed.
``compare`` turns this into a status. The record is one JSON file; its
writes are atomic.
"""

# -- Imports ------------------------------------------------------------------

import json
import os
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from icoremote.s3.client import file_sha256
from icoremote.store import RemoteObject

# -- Classes ------------------------------------------------------------------


class SyncStatus(StrEnum):
    """How a local file relates to its remote object"""

    NOT_UPLOADED = "not_uploaded"
    UP_TO_DATE = "up_to_date"
    OUTDATED = "outdated"
    """The local file changed: the remote object is older"""
    REMOTE_CHANGED = "remote_changed"
    """The remote object changed (and the local file is not newer)"""
    REMOTE_ONLY = "remote_only"
    """There is no local file"""
    ERROR = "error"


@dataclass(frozen=True)
class SyncEntry:
    """The state of a file and its object at the last upload or download"""

    remote_id: str
    etag: str | None
    sha256: str
    size: int
    mtime_ns: int
    synced_at: str


class SyncRecord:
    """The JSON file ``path`` with the entries and the hash cache"""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._entries: dict[str, SyncEntry] = {}
        self._hashes: dict[str, dict[str, Any]] = {}
        self._load()

    # -- Entries --------------------------------------------------------------

    def entry(self, name: str) -> SyncEntry | None:
        """What was recorded at the last upload or download of ``name``"""

        with self._lock:
            return self._entries.get(name)

    def record(
        self,
        name: str,
        path: str | os.PathLike[str],
        remote: RemoteObject,
        sha256: str | None = None,
    ) -> SyncEntry:
        """The local file ``path`` and ``remote`` are in sync now"""

        stat = Path(path).stat()
        digest = sha256 or str(remote.details.get("sha256") or "")
        if not digest:
            digest = self.local_sha256(name, path)
        entry = SyncEntry(
            remote_id=remote.remote_id,
            etag=remote.etag,
            sha256=digest,
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            synced_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        with self._lock:
            self._entries[name] = entry
            self._hashes[name] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": digest,
            }
            self._save()
        return entry

    def forget(self, name: str) -> None:
        """Remove what is known about ``name``"""

        with self._lock:
            self._entries.pop(name, None)
            self._hashes.pop(name, None)
            self._save()

    # -- Hashes ---------------------------------------------------------------

    def local_sha256(self, name: str, path: str | os.PathLike[str]) -> str:
        """SHA-256 of a local file (read only if it changed since the last
        time)"""

        stat = Path(path).stat()
        with self._lock:
            cached = self._hashes.get(name)
        if (
            cached
            and cached["size"] == stat.st_size
            and cached["mtime_ns"] == stat.st_mtime_ns
        ):
            return str(cached["sha256"])
        digest = file_sha256(path)
        with self._lock:
            self._hashes[name] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": digest,
            }
            self._save()
        return digest

    # -- File -----------------------------------------------------------------

    def _load(self) -> None:
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
            self._entries = {
                name: SyncEntry(**entry)
                for name, entry in content.get("files", {}).items()
            }
            self._hashes = dict(content.get("hashes", {}))
        except (FileNotFoundError, ValueError, TypeError, AttributeError):
            self._entries, self._hashes = {}, {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = {
            "files": {n: asdict(e) for n, e in self._entries.items()},
            "hashes": self._hashes,
        }
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(content), encoding="utf-8")
        temporary.replace(self.path)


# -- Functions ----------------------------------------------------------------


def parse_time(text: str | None) -> datetime | None:
    """A time as S3 reports it (ISO 8601 in listings, an HTTP date in the
    ``Last-Modified`` header)"""

    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def compare(
    name: str,
    path: str | os.PathLike[str],
    remote: RemoteObject | None,
    record: SyncRecord,
) -> SyncStatus:
    """How the local file ``path`` relates to the remote object ``remote``

    ``remote.details["sha256"]`` is the hash of the object (from its index);
    without it only the sizes are compared. A file is read (hashed) only if
    its size or modification time differs from the last sync.
    """

    if remote is None:
        return SyncStatus.NOT_UPLOADED
    stat = Path(path).stat()
    entry = record.entry(name)
    unchanged = (
        entry is not None
        and entry.size == stat.st_size
        and entry.mtime_ns == stat.st_mtime_ns
    )
    if unchanged and entry and remote.etag and remote.etag == entry.etag:
        return SyncStatus.UP_TO_DATE

    remote_sha = remote.details.get("sha256")
    if not remote_sha:
        return _without_hash(stat.st_size, stat.st_mtime, remote)

    local_sha = (
        entry.sha256
        if unchanged and entry
        else record.local_sha256(name, path)
    )
    if local_sha == remote_sha:
        return SyncStatus.UP_TO_DATE
    if entry is None:
        return _by_time(stat.st_mtime, remote)
    return _differs_since_sync(entry, local_sha, remote)


def _without_hash(size: int, mtime: float, remote: RemoteObject) -> SyncStatus:
    """An object without index (uploaded by someone else): sizes only"""

    if remote.size is not None and remote.size == size:
        return SyncStatus.UP_TO_DATE
    return _by_time(mtime, remote)


def _differs_since_sync(
    entry: SyncEntry, local_sha: str, remote: RemoteObject
) -> SyncStatus:
    """The file and the object differ and were in sync once: who changed?"""

    if local_sha == entry.sha256 or remote.etag != entry.etag:
        # The object changed (also if the file changed: update would be a
        # conflict, the user decides)
        return SyncStatus.REMOTE_CHANGED
    return SyncStatus.OUTDATED


def _by_time(local_mtime: float, remote: RemoteObject) -> SyncStatus:
    """Without history the newer one wins"""

    remote_time = parse_time(remote.last_modified)
    if remote_time is not None and remote_time.timestamp() > local_mtime:
        return SyncStatus.REMOTE_CHANGED
    return SyncStatus.OUTDATED
