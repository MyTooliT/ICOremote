"""The interface of a remote target

Every backend (Trident today, S3-compatible storage next) implements
``RemoteStore``. The application (ICOapi, ICOanalyze, ICOreport-api) only
knows this interface and the ``Capabilities`` of the backend, so the user
interface can hide what a target cannot do.
"""

# -- Imports ------------------------------------------------------------------

from dataclasses import dataclass, field
from os import PathLike
from typing import Any, Protocol, runtime_checkable

# -- Classes ------------------------------------------------------------------


@dataclass(frozen=True)
class Capabilities:
    """What a backend (with the credentials it has) can do"""

    can_list: bool = True
    can_read: bool = False
    """Download of objects"""
    can_write: bool = True
    """Upload and replace of objects"""
    metadata_index: bool = False
    """The backend keeps a searchable index of the metadata"""
    virtual_groups: bool = False
    """Objects can be put into virtual groups"""
    async_status: bool = False
    """Objects are processed after the upload (statuses like ``updating``)"""


@dataclass(frozen=True)
class RemoteObject:
    """An object of a remote target, independent of the backend"""

    remote_id: str
    """Opaque identifier (Trident: the ID as text, S3: the key)"""
    name: str
    size: int | None = None
    last_modified: str | None = None
    etag: str | None = None
    status: str | None = None
    """Status of the backend (Trident: ``available``, ``updating``, ...)"""
    details: dict[str, Any] = field(default_factory=dict)
    """Everything else the backend reports"""


@runtime_checkable
class RemoteStore(Protocol):
    """A remote target"""

    @property
    def capabilities(self) -> Capabilities:
        """What the backend can do"""

    def authenticate(self) -> None:
        """Log in (does nothing if already logged in)"""

    def is_authenticated(self) -> bool:
        """``True`` if the store is logged in"""

    def revoke_auth(self) -> None:
        """Forget the login"""

    def list_objects(self) -> list[RemoteObject]:
        """The objects of the target"""

    def upload(
        self,
        path: str | PathLike[str],
        name: str,
        metadata: dict[str, Any],
        *,
        virtual_group: str | None = None,
    ) -> RemoteObject | None:
        """Upload the file at ``path`` as a new object called ``name``

        ``metadata`` is what the application knows about the recording (the
        index of ICOschema). Returns the object (``None`` if the backend does
        not report it)."""

    def replace(
        self,
        remote_id: str,
        path: str | PathLike[str],
        metadata: dict[str, Any] | None = None,
    ) -> RemoteObject | None:
        """Replace the content of the object ``remote_id`` with the file"""

    def download(
        self, remote_id: str, destination: str | PathLike[str]
    ) -> None:
        """Download the object ``remote_id`` into the file ``destination``"""
