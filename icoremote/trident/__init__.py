"""The Trident backend (moved from ICOapi without a change of behavior)"""

from icoremote.trident.client import (
    FileUploadDetails,
    RemoteObjectDetails,
    RemoteObjectListDetails,
    StorageClient,
    validate_presign_url,
)
from icoremote.trident.connection import (
    AuthorizationError,
    HostNotFoundError,
    PresignError,
)

__all__ = [
    "AuthorizationError",
    "FileUploadDetails",
    "HostNotFoundError",
    "PresignError",
    "RemoteObjectDetails",
    "RemoteObjectListDetails",
    "StorageClient",
    "validate_presign_url",
]
