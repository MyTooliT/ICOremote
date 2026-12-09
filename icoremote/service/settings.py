"""Settings of the service, read from ``ICOREMOTE_*`` environment variables"""

# -- Imports ------------------------------------------------------------------

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# -- Globals ------------------------------------------------------------------

DEFAULT_PORT = 33240

# -- Classes ------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    """What the environment asks for"""

    data_dir: Path = Path("/data")
    """Target, keys (``secrets/``) and sync record"""
    files_dir: Path = Path("/files")
    """The recordings that are uploaded and downloaded"""
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    token: str | None = None
    """Bearer token of every route except ``/health``"""
    allow_open: bool = False
    """Allow a start without token on an address other than loopback"""

    @property
    def is_loopback(self) -> bool:
        """The service only listens on this machine"""

        if self.host == "localhost":
            return True
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return False

    def check(self) -> None:
        """``ValueError`` if the service would be open to the network
        without a token and nobody said that is fine"""

        if self.token is None and not self.is_loopback and not self.allow_open:
            raise ValueError(
                "Set ICOREMOTE_TOKEN to a secret, or listen on 127.0.0.1, or"
                " set ICOREMOTE_ALLOW_OPEN=1 if the network is trusted."
            )

    @classmethod
    def from_environment(
        cls, env: Mapping[str, str] | None = None
    ) -> "Settings":
        """Read the settings (``ValueError`` for a port that is no number)"""

        values = os.environ if env is None else env
        try:
            port = int(values.get("ICOREMOTE_PORT", "") or DEFAULT_PORT)
        except ValueError:
            raise ValueError("ICOREMOTE_PORT must be a number") from None
        return cls(
            data_dir=Path(values.get("ICOREMOTE_DATA_DIR", "/data")),
            files_dir=Path(values.get("ICOREMOTE_FILES_DIR", "/files")),
            host=values.get("ICOREMOTE_HOST", "").strip() or "127.0.0.1",
            port=port,
            token=values.get("ICOREMOTE_TOKEN", "").strip() or None,
            allow_open=values.get("ICOREMOTE_ALLOW_OPEN", "").strip().lower()
            in {"1", "true", "yes", "on"},
        )
