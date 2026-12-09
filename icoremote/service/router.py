"""The routes of the remote target, with the application behind them as hooks

The same routes as ``/remote/*`` of ICOapi (target, credentials, test, files,
upload, update, download), without anything that is specific to an
application: where the recordings are, how an index is made and whether a file
may be touched right now are hooks.
"""

# -- Imports ------------------------------------------------------------------

import dataclasses
import hmac
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException

from icoremote.errors import (
    AuthorizationError,
    ConflictError,
    HostNotFoundError,
    NotConfiguredError,
    ObjectNotFoundError,
    RemoteError,
)
from icoremote.s3.client import S3Credentials
from icoremote.s3.store import S3Store
from icoremote.store import RemoteObject
from icoremote.sync import SyncRecord, SyncStatus, compare
from icoremote.target import TargetFile

logger = logging.getLogger(__name__)

# -- Hooks --------------------------------------------------------------------


def size_only_index(path: Path) -> dict[str, Any]:
    """Index without ICOschema: only what the file system knows"""

    return {"file": {"size": path.stat().st_size}, "sources": []}


def icoschema_index(path: Path) -> dict[str, Any]:
    """Index through ICOschema (a file it cannot read gets the short index)"""

    try:
        import icoschema  # noqa: PLC0415

        return icoschema.extract_index(path)  # type: ignore[no-any-return]
    except ImportError:
        return size_only_index(path)
    except (ValueError, OSError) as error:
        logger.warning("No index for %s: %s", path, error)
        return {**size_only_index(path), "unavailable": str(error)}


def default_index() -> Callable[[Path], dict[str, Any]]:
    """ICOschema if it is installed, else the size only"""

    try:
        import icoschema  # noqa: F401, PLC0415
    except ImportError:
        return size_only_index
    return icoschema_index


@dataclass
class Hooks:
    """What the application tells the router"""

    files_dir: Callable[[], Path]
    """Where the recordings are"""
    index_for: Callable[[Path], dict[str, Any]] = field(
        default_factory=default_index
    )
    """The index (metadata) of a recording"""
    busy: Callable[[str], bool] = lambda _name: False
    """Whether a file must not be touched now (being written)"""


# -- Helpers ------------------------------------------------------------------


def http_error(error: RemoteError) -> HTTPException:
    """The HTTP answer for an error of the remote target"""

    if isinstance(error, NotConfiguredError | ConflictError):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, ObjectNotFoundError):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, HostNotFoundError | AuthorizationError):
        return HTTPException(status_code=502, detail=str(error))
    return HTTPException(status_code=502, detail=str(error))


def version_of(path: Path) -> dict[str, Any]:
    """Size and modification time of a local file"""

    stat = path.stat()
    return {
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(
            timespec="seconds"
        ),
    }


def token_guard(token: str | None) -> Callable[..., None]:
    """Dependency: the bearer token (nothing to check without one)"""

    def check(authorization: Annotated[str | None, Header()] = None) -> None:
        if token is None:
            return
        given = (authorization or "").removeprefix("Bearer ").strip()
        if hmac.compare_digest(given.encode(), token.encode()):
            return
        kind = "auth_invalid" if given else "auth_required"
        # Structured error format (``{"detail": [{loc, msg, type}]}``)
        raise HTTPException(
            status_code=401,
            detail=[
                {
                    "loc": ["header", "authorization"],
                    "msg": "A valid bearer token is needed.",
                    "type": kind,
                }
            ],
            headers={"WWW-Authenticate": "Bearer"},
        )

    return check


# -- Router -------------------------------------------------------------------


class Routes:
    """The handlers of the routes: one method per route"""

    def __init__(
        self, target: TargetFile, record: SyncRecord, hooks: Hooks
    ) -> None:
        self.target = target
        self.record = record
        self.hooks = hooks

    # -- Helpers --------------------------------------------------------------

    def store(self) -> S3Store:
        """The store (409 without target or keys)"""

        try:
            return self.target.store()
        except NotConfiguredError as error:
            raise http_error(error) from None

    def local_path(self, name: str, *, must_exist: bool = True) -> Path:
        """Path of a file of the folder (400 outside, 404 if missing)"""

        if name != os.path.basename(name) or name.startswith("."):
            raise HTTPException(status_code=400, detail="Invalid file name.")
        path = self.hooks.files_dir() / name
        if must_exist and not path.is_file():
            raise HTTPException(status_code=404, detail="File not found.")
        return path

    def not_busy(self, name: str) -> None:
        """409 while the application uses the file"""

        if self.hooks.busy(name):
            raise HTTPException(
                status_code=409, detail="The file is in use right now."
            )

    # -- Target and keys ------------------------------------------------------

    def get_target(self) -> dict[str, Any]:
        """The target and what is known about the keys (never the secret)"""

        return {
            "connection": self.target.connection(),
            "credentials": self.target.credentials.describe(),
        }

    def put_target(
        self, connection: Annotated[dict[str, Any], Body()]
    ) -> dict[str, Any]:
        """Set the S3 target"""

        try:
            self.target.save(connection)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        return self.get_target()

    def put_credentials(
        self,
        access_key_id: Annotated[str, Body()],
        secret_access_key: Annotated[str, Body()],
        session_token: Annotated[str | None, Body()] = None,
    ) -> dict[str, Any]:
        """Save the keys"""

        self.target.credentials.save_s3(
            S3Credentials(
                access_key_id.strip(),
                secret_access_key.strip(),
                session_token or None,
            )
        )
        self.target.reset()
        return self.get_target()

    def delete_credentials(self) -> dict[str, Any]:
        """Remove the saved keys"""

        self.target.credentials.clear()
        self.target.reset()
        return self.get_target()

    def test_connection(self) -> dict[str, Any]:
        """What the keys may do (list, read, write, delete)"""

        return dataclasses.asdict(self.store().test())

    # -- Files ----------------------------------------------------------------

    def list_files(self) -> dict[str, Any]:
        """The objects of the target and the status of every local file"""

        remote = self.store()
        try:
            objects = {o.name: o for o in remote.list_with_index()}
        except RemoteError as error:
            raise http_error(error) from None
        local: dict[str, Any] = {}
        folder = self.hooks.files_dir()
        for entry in sorted(folder.iterdir()) if folder.is_dir() else []:
            if not entry.is_file() or entry.name.startswith("."):
                continue
            found = objects.get(entry.name)
            try:
                status = compare(entry.name, entry, found, self.record)
            except OSError:
                status = SyncStatus.ERROR
            local[entry.name] = {
                "status": status.value,
                "remote_modified": found.last_modified if found else None,
            }
        return {
            "objects": [dataclasses.asdict(o) for o in objects.values()],
            "local": local,
        }

    def upload(
        self, filename: Annotated[str, Body(embed=True)]
    ) -> dict[str, Any]:
        """Upload a file that is not on the target yet"""

        remote = self.store()
        path = self.local_path(filename)
        self.not_busy(filename)
        try:
            done = remote.upload(path, filename, self.hooks.index_for(path))
        except RemoteError as error:
            raise http_error(error) from None
        self.record.record(filename, path, done)
        return {"status": "up_to_date", "remote": dataclasses.asdict(done)}

    def update(
        self, filename: Annotated[str, Body(embed=True)]
    ) -> dict[str, Any]:
        """Replace the object with the changed file (409 if it changed)"""

        remote = self.store()
        path = self.local_path(filename)
        self.not_busy(filename)
        entry = self.record.entry(filename)
        try:
            done = remote.replace(
                filename,
                path,
                self.hooks.index_for(path),
                expected_etag=entry.etag if entry else None,
            )
        except RemoteError as error:
            raise http_error(error) from None
        self.record.record(filename, path, done)
        return {"status": "up_to_date", "remote": dataclasses.asdict(done)}

    def download(
        self,
        filename: Annotated[str, Body()],
        resolution: Annotated[
            Literal["overwrite", "discard"] | None, Body()
        ] = None,
    ) -> dict[str, Any]:
        """Download an object (409 ``exists`` with both versions if a
        different local file of that name exists)"""

        remote = self.store()
        path = self.local_path(filename, must_exist=False)
        self.not_busy(filename)
        try:
            found = next(
                (o for o in remote.list_with_index() if o.name == filename),
                None,
            )
            if found is None:
                raise HTTPException(
                    status_code=404, detail="Object not found."
                )
            answer = self.existing(filename, path, found, resolution)
            if answer is not None:
                return answer
            path.parent.mkdir(parents=True, exist_ok=True)
            remote.download(found.remote_id, path)
        except RemoteError as error:
            raise http_error(error) from None
        self.record.record(filename, path, found)
        return {"status": "downloaded", "local": version_of(path)}

    def existing(
        self,
        filename: str,
        path: Path,
        found: RemoteObject,
        resolution: str | None,
    ) -> dict[str, Any] | None:
        """What to do with a local file of the same name: an answer (nothing
        to download), or ``None`` (download, it is replaced)"""

        if not path.is_file():
            return None
        if (
            compare(filename, path, found, self.record)
            == SyncStatus.UP_TO_DATE
        ):
            return {"status": "identical"}
        if resolution == "discard":
            return {"status": "discarded"}
        if resolution != "overwrite":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "exists",
                    "local": version_of(path),
                    "remote": {
                        "size": found.size,
                        "modified": found.last_modified,
                    },
                },
            )
        return None


def create_router(
    target: TargetFile,
    record: SyncRecord,
    hooks: Hooks,
    token: str | None = None,
) -> APIRouter:
    """The router (prefix ``/remote``) for one target and one folder"""

    routes = Routes(target, record, hooks)
    router = APIRouter(
        prefix="/remote",
        tags=["Remote"],
        dependencies=[Depends(token_guard(token))],
    )
    for method, path, handler in (
        ("GET", "/target", routes.get_target),
        ("PUT", "/target", routes.put_target),
        ("PUT", "/credentials", routes.put_credentials),
        ("DELETE", "/credentials", routes.delete_credentials),
        ("POST", "/test", routes.test_connection),
        ("GET", "/files", routes.list_files),
        ("POST", "/upload", routes.upload),
        ("POST", "/update", routes.update),
        ("POST", "/download", routes.download),
    ):
        router.add_api_route(path, handler, methods=[method])
    return router
