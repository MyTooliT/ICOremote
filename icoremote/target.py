"""The saved S3 target of an application that has no ``dataspace.yaml``

Used by applications that keep one target: the target (no secret) is a JSON
file in the data directory, the keys are in a :class:`CredentialStore`
(``secrets/`` of the data directory, or the ``ICOREMOTE_S3_*`` environment
variables). The store is built once and rebuilt when the target or the keys
change.
"""

# -- Imports ------------------------------------------------------------------

import json
import threading
from pathlib import Path
from typing import Any

from icoremote.config import s3_from_connection
from icoremote.errors import NotConfiguredError
from icoremote.s3.store import S3Store
from icoremote.secrets import CredentialStore

# -- Classes ------------------------------------------------------------------

SECRET_KEYS = frozenset(
    {"access_key_id", "secret_access_key", "session_token"}
)


class TargetFile:
    """Target, credentials and the store of one application"""

    def __init__(self, data_dir: str | Path) -> None:
        data = Path(data_dir)
        self.file = data / "remote" / "target.json"
        self.credentials = CredentialStore(data / "secrets")
        self._lock = threading.Lock()
        self._store: S3Store | None = None
        self._key: str | None = None

    def connection(self) -> dict[str, Any] | None:
        """The saved target (without any secret), ``None`` if there is none"""

        try:
            content = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return content if isinstance(content, dict) else None

    def save(self, connection: dict[str, Any]) -> None:
        """Validate and save a target (``ValueError`` names the problems)"""

        if SECRET_KEYS & connection.keys():
            raise ValueError("keys are set with the credentials")
        s3_from_connection({**connection, "connector": "s3"})
        self.file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.file.with_name(self.file.name + ".tmp")
        temporary.write_text(json.dumps(connection), encoding="utf-8")
        temporary.replace(self.file)
        self.reset()

    def reset(self) -> None:
        """Forget the store (the target or the keys changed)"""

        with self._lock:
            if self._store is not None:
                self._store.revoke_auth()
            self._store = None
            self._key = None

    def store(self) -> S3Store:
        """The store; ``NotConfiguredError`` without a valid target or keys"""

        connection = self.connection()
        if connection is None:
            raise NotConfiguredError("There is no remote target set up")
        try:
            target, _ = s3_from_connection({**connection, "connector": "s3"})
        except ValueError as error:
            raise NotConfiguredError(
                f"The target is not valid: {error}"
            ) from None
        credentials = self.credentials.load_s3()
        if credentials is None:
            raise NotConfiguredError("There are no credentials")
        key = json.dumps(connection, sort_keys=True) + repr(
            (credentials.access_key_id, credentials.secret_access_key)
        )
        with self._lock:
            if self._store is None or self._key != key:
                self._store = S3Store(target, credentials)
                self._key = key
            return self._store
