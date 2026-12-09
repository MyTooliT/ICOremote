import json
import logging
from dataclasses import dataclass, field
from http.client import HTTPException
from os import PathLike
from typing import Any

import requests

from icoremote.store import Capabilities, RemoteObject
from icoremote.trident.connection import (
    METHODS,
    BearerAuthConnection,
    BearerAuthRoutes,
    RouteDescription,
)

logger = logging.getLogger(__name__)


class HostNotFoundError(HTTPException):
    """Error for host not found"""


class AuthorizationError(HTTPException):
    """Error for authorization error"""


class PresignError(HTTPException):
    """Error representing failure in presigning"""


@dataclass
class FileUploadDetails:
    key: str
    name: str
    description: str | None = None
    author: str | None = None
    expiresInSeconds: int = 600
    metadata: dict = field(default_factory=dict)
    virtual_group: str | None = None


@dataclass
class RemoteObjectDetails:
    id: int
    bucket: str
    objectname: str
    name: str
    description: str | None
    metadata: dict
    created_at: str
    s3_lastmodified: str | None
    s3_size: int
    origin: str
    author: str
    type: str
    etag: str | None
    last_status: str
    last_status_time: str
    secrets_count: int
    access_total_count: int
    access_week_count: int
    last_access_time: str | None
    active_offerings_count: int
    virtual_group: Any | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RemoteObjectDetails":
        return cls(**d)


@dataclass
class RemoteObjectListDetails:
    files: list[RemoteObjectDetails]
    total: int
    page: int
    size: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RemoteObjectListDetails":
        files = [RemoteObjectDetails.from_dict(x) for x in d.get("files", [])]
        return cls(
            files=files,
            total=d["total"],
            page=d["page"],
            size=d["size"],
        )


class StorageClient:
    def __init__(
        self,
        service: str,
        username: str,
        password: str,
        domain: str,
    ):
        settings = BearerAuthRoutes(
            auth=RouteDescription(
                method=METHODS.POST,
                endpoint="auth/login",
                field_name="access_token",
            ),
            refresh_auth=RouteDescription(
                method=METHODS.POST,
                endpoint="auth/refresh",
                field_name="refresh_token",
            ),
        )
        self.connection = BearerAuthConnection(
            service, username, password, domain, settings
        )

    def get_client(self):
        return self.connection

    def get_remote_objects(self) -> RemoteObjectListDetails:
        try:
            response = self.connection.get("/management/files")
        except Exception:
            logger.error("Error getting remote objects.")
            raise HTTPException from None

        try:
            return RemoteObjectListDetails.from_dict(response.json())
        except json.decoder.JSONDecodeError as e:
            if response.status_code == 200:
                logger.info("No remote objects found.")
                return RemoteObjectListDetails([], 0, 0, 0)
            logger.error(f"Error with decoding JSON response: {e}")
            return RemoteObjectListDetails([], 0, 0, 0)

    def upload_file(
        self,
        file_path: str | PathLike[str],
        object_details: FileUploadDetails,
    ):
        try:
            presigned_url_response = self.connection.post(
                "/management/files",
                data=object_details.__dict__,
            )
        except Exception as e:
            logger.error("Error getting presigned URL for upload.")
            raise PresignError from e

        presigned_url = validate_presign_url(presigned_url_response)

        with open(file_path, "rb") as f:
            return requests.put(presigned_url, data=f)

    def update_file(self, file_id: int, file_path: str | PathLike):
        presigned_url_response = self.connection.get(
            f"/management/files/{file_id}/upload-url",
        )

        presigned_url = validate_presign_url(presigned_url_response)

        with open(file_path, "rb") as f:
            return requests.put(presigned_url, data=f)

    # -- The interface of ``icoremote.store.RemoteStore`` ---------------------
    #
    # Additions: they call the methods above and change nothing about what is
    # sent to Trident.

    @property
    def capabilities(self) -> Capabilities:
        """What Trident can do (no download: its endpoint is not used yet)"""

        return Capabilities(
            can_list=True,
            can_read=False,
            can_write=True,
            metadata_index=True,
            virtual_groups=True,
            async_status=True,
        )

    def list_objects(self) -> list[RemoteObject]:
        """The objects of Trident (the first page, like ``get_remote_objects``)"""

        return [
            RemoteObject(
                remote_id=str(item.id),
                name=item.name,
                size=item.s3_size,
                last_modified=item.s3_lastmodified,
                etag=item.etag,
                status=item.last_status,
                details=item.__dict__,
            )
            for item in self.get_remote_objects().files
        ]

    def upload(
        self,
        path: str | PathLike[str],
        name: str,
        metadata: dict[str, Any],
        *,
        virtual_group: str | None = None,
    ) -> None:
        """Register ``path`` as ``name`` with its metadata and upload it"""

        self.upload_file(
            path,
            FileUploadDetails(
                key=name,
                name=name,
                metadata=metadata,
                virtual_group=virtual_group,
            ),
        )

    def replace(
        self,
        remote_id: str,
        path: str | PathLike[str],
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Replace the content of the object ``remote_id`` (Trident keeps its
        metadata: ``metadata`` is not sent)"""

        self.update_file(int(remote_id), path)

    def download(
        self, remote_id: str, destination: str | PathLike[str]
    ) -> None:
        """Not available for Trident yet"""

        raise NotImplementedError("Trident download is not implemented")

    def authenticate(self, *args, **kwargs):
        self.connection.authenticate()

    def refresh(self, *args, **kwargs):
        self.connection.refresh_authentication()

    def is_authenticated(self):
        return self.connection.is_authenticated()

    def revoke_auth(self):
        self.connection.session.close()
        self.connection.session = requests.Session()


def validate_presign_url(response: requests.Response) -> str:
    if response.status_code // 100 != 2:
        logger.error(
            "Error validating presigned URL: code"
            f" {response.status_code} with"
            f" {response.text}"
        )
        raise PresignError

    data = response.json()
    presigned_url = data["presignedUrl"]
    if not presigned_url:
        logger.error(
            "Error getting presigned URL for upload: no presigned URL"
            " returned."
        )
        raise PresignError

    # The query string of a presigned URL is a credential: it is not logged
    logger.info(f"Got presigned URL for upload: {presigned_url.split('?')[0]}")

    return presigned_url
