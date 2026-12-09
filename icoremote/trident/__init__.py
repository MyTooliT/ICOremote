"""The Trident backend (moved from ICOapi without a change of behavior)"""

from icoremote.trident.client import (
    AuthorizationError,
    FileUploadDetails,
    HostNotFoundError,
    PresignError,
    RemoteObjectDetails,
    RemoteObjectListDetails,
    StorageClient,
    validate_presign_url,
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
