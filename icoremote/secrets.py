"""Storage of the credentials of a remote target

The credentials are kept apart from the target (endpoint, bucket, ...): in a
file that only the user can read, in its own folder (so a backup of the
configuration does not copy it). Nothing here returns a secret to a caller
that only wants to show the state: ``describe`` gives a hint, never the
secret. Environment variables override the file (headless installs).

On systems without POSIX permissions (Windows) the mode of the file is not
enforced; the folder of the application is the protection there.
"""

# -- Imports ------------------------------------------------------------------

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from icoremote.s3.client import S3Credentials

# -- Constants ----------------------------------------------------------------

FILE_NAME = "credentials.json"
ENV_PREFIX = "ICOREMOTE_S3_"

# -- Classes ------------------------------------------------------------------


class CredentialStore:
    """Credentials of the target in ``directory``"""

    def __init__(
        self,
        directory: str | os.PathLike[str],
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.environ = os.environ if environ is None else environ

    @property
    def path(self) -> Path:
        """The file with the credentials"""

        return self.directory / FILE_NAME

    # -- S3 -------------------------------------------------------------------

    def load_s3(self) -> S3Credentials | None:
        """The S3 credentials: from the environment, else from the file"""

        key = self.environ.get(f"{ENV_PREFIX}ACCESS_KEY_ID")
        secret = self.environ.get(f"{ENV_PREFIX}SECRET_ACCESS_KEY")
        if key and secret:
            return S3Credentials(
                key,
                secret,
                self.environ.get(f"{ENV_PREFIX}SESSION_TOKEN") or None,
            )
        stored = self._read().get("s3")
        if not isinstance(stored, dict):
            return None
        key, secret = (
            stored.get("access_key_id"),
            stored.get("secret_access_key"),
        )
        if not key or not secret:
            return None
        return S3Credentials(key, secret, stored.get("session_token") or None)

    def save_s3(self, credentials: S3Credentials) -> None:
        """Store the S3 credentials (replaces the ones stored before)"""

        content = self._read()
        content["s3"] = {
            "access_key_id": credentials.access_key_id,
            "secret_access_key": credentials.secret_access_key,
            "session_token": credentials.session_token,
        }
        self._write(content)

    def clear(self) -> None:
        """Delete all stored credentials"""

        self.path.unlink(missing_ok=True)

    def describe(self) -> dict[str, Any]:
        """What is stored, without the secret: for the user interface"""

        credentials = self.load_s3()
        from_environment = bool(
            self.environ.get(f"{ENV_PREFIX}ACCESS_KEY_ID")
            and self.environ.get(f"{ENV_PREFIX}SECRET_ACCESS_KEY")
        )
        if credentials is None:
            return {"configured": False}
        key = credentials.access_key_id
        return {
            "configured": True,
            "access_key_id_hint": f"{key[:2]}…{key[-4:]}"
            if len(key) > 8
            else "…",
            "source": "environment" if from_environment else "file",
            "session_token": credentials.session_token is not None,
        }

    # -- File -----------------------------------------------------------------

    def _read(self) -> dict[str, Any]:
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return content if isinstance(content, dict) else {}

    def _write(self, content: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(NotImplementedError, OSError):
            self.directory.chmod(0o700)
        # The file is created with its final mode: it is never readable by
        # others, not even for a moment
        descriptor, temporary = tempfile.mkstemp(
            dir=self.directory, prefix=".credentials-"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(content, file)
            Path(temporary).chmod(0o600)
            Path(temporary).replace(self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
