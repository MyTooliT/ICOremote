"""A small S3 client for S3-compatible storage (AWS, Hetzner, Ceph, ...)

Built on ``requests`` and the signer in ``sigv4``: list (paginated), head,
streaming download, upload (multipart above a threshold, with a retry per
part) and delete. Path-style addressing is the default, since it works with
every endpoint; virtual-host style is a setting.

Every request is signed with the hash of its body. The headers sent are
only the ones S3 needs: no checksum headers that other implementations of the
API reject.
"""

# -- Imports ------------------------------------------------------------------

import hashlib
import logging
import os
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Literal
from urllib.parse import quote, unquote_plus, urlsplit

import requests

from icoremote.errors import (
    AuthorizationError,
    ConflictError,
    HostNotFoundError,
    ObjectNotFoundError,
    RemoteResponseError,
)
from icoremote.s3.sigv4 import EMPTY_SHA256, SigV4Auth

logger = logging.getLogger(__name__)

# -- Constants ----------------------------------------------------------------

MIB = 2**20
MIN_PART_SIZE = 5 * MIB
CHUNK = MIB
META_PREFIX = "x-amz-meta-"

# -- Classes ------------------------------------------------------------------


@dataclass(frozen=True)
class S3Target:
    """Where the objects are (no secrets)"""

    endpoint: str
    """``https://host[:port]`` of the S3 API"""
    bucket: str
    region: str = "us-east-1"
    prefix: str = ""
    """Folder in the bucket: every key of the target starts with it"""
    addressing: Literal["path", "virtual"] = "path"
    verify: bool | str = True
    """Check the certificate: ``True``, ``False`` or the path of a CA bundle"""
    timeout: tuple[float, float] = (10.0, 120.0)
    """Seconds to connect and to wait for an answer"""
    multipart_threshold: int = 64 * MIB
    part_size: int = 16 * MIB

    def key(self, name: str) -> str:
        """Key of the object ``name`` of the target"""

        prefix = self.prefix.strip("/")
        return f"{prefix}/{name}" if prefix else name


@dataclass(frozen=True)
class S3Credentials:
    """Access key of an S3 user"""

    access_key_id: str
    secret_access_key: str = field(repr=False)
    session_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class S3Object:
    """An object as the bucket lists it or answers a HEAD request"""

    key: str
    size: int
    last_modified: str | None
    etag: str | None
    metadata: dict[str, str] = field(default_factory=dict)
    """User metadata (``x-amz-meta-*``, names in lower case)"""


class S3Client:
    """Client of one bucket"""

    def __init__(self, target: S3Target, credentials: S3Credentials) -> None:
        self.target = target
        self.session = requests.Session()
        self.session.auth = SigV4Auth(
            credentials.access_key_id,
            credentials.secret_access_key,
            target.region,
            credentials.session_token,
        )
        self.session.verify = target.verify

    def close(self) -> None:
        """Close the connections"""

        self.session.close()

    # -- Requests -------------------------------------------------------------

    def _url(self, key: str = "", query: dict[str, str] | None = None) -> str:
        parts = urlsplit(self.target.endpoint)
        encoded = quote(key, safe="/-_.~")
        if self.target.addressing == "virtual":
            host = f"{self.target.bucket}.{parts.netloc}"
            path = f"/{encoded}"
        else:
            host = parts.netloc
            path = f"/{self.target.bucket}" + (f"/{encoded}" if key else "")
        url = f"{parts.scheme}://{host}{path}"
        if query:
            url += "?" + "&".join(
                f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
                for k, v in sorted(query.items())
            )
        return url

    def _request(
        self,
        method: str,
        key: str = "",
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        data: bytes | BinaryIO | None = None,
        payload_hash: str | None = None,
        stream: bool = False,
        expected: tuple[int, ...] = (200,),
    ) -> requests.Response:
        headers = dict(headers or {})
        if payload_hash is None:
            if isinstance(data, bytes):
                payload_hash = hashlib.sha256(data).hexdigest()
            elif data is None:
                payload_hash = EMPTY_SHA256
            else:
                raise ValueError("A streamed body needs its payload hash")
        headers["x-amz-content-sha256"] = payload_hash
        try:
            response = self.session.request(
                method,
                self._url(key, query),
                headers=headers,
                data=data,
                stream=stream,
                timeout=self.target.timeout,
            )
        except requests.exceptions.RequestException as error:
            raise HostNotFoundError(
                f"Could not reach {self.target.endpoint}: {error}"
            ) from error
        if response.status_code not in expected:
            raise _error_of(response)
        return response

    # -- Listing --------------------------------------------------------------

    def list_objects(self, prefix: str = "") -> Iterator[S3Object]:
        """All objects whose key starts with ``prefix`` (all pages)"""

        token: str | None = None
        while True:
            query = {"list-type": "2", "encoding-type": "url"}
            if prefix:
                query["prefix"] = prefix
            if token:
                query["continuation-token"] = token
            root = _xml(self._request("GET", query=query).content)
            encoded = _text(root, "EncodingType") == "url"
            for item in _children(root, "Contents"):
                key = _text(item, "Key") or ""
                yield S3Object(
                    key=unquote_plus(key) if encoded else key,
                    size=int(_text(item, "Size") or 0),
                    last_modified=_text(item, "LastModified"),
                    etag=_unquote_etag(_text(item, "ETag")),
                )
            if _text(root, "IsTruncated") != "true":
                return
            token = _text(root, "NextContinuationToken")
            if not token:
                return

    def head_bucket(self) -> None:
        """Check that the bucket exists and that the credentials work"""

        self._request("HEAD")

    def head_object(self, key: str) -> S3Object:
        """Size, ETag and user metadata of an object"""

        response = self._request("HEAD", key)
        return S3Object(
            key=key,
            size=int(response.headers.get("content-length", 0)),
            last_modified=response.headers.get("last-modified"),
            etag=_unquote_etag(response.headers.get("etag")),
            metadata={
                name.lower().removeprefix(META_PREFIX): value
                for name, value in response.headers.items()
                if name.lower().startswith(META_PREFIX)
            },
        )

    # -- Download -------------------------------------------------------------

    def get_bytes(self, key: str, max_bytes: int = 4 * MIB) -> bytes:
        """The content of a small object"""

        response = self._request("GET", key, stream=True)
        content = b""
        for chunk in response.iter_content(CHUNK):
            content += chunk
            if len(content) > max_bytes:
                response.close()
                raise RemoteResponseError(
                    f"{key} is larger than {max_bytes} bytes"
                )
        return content

    def download(
        self,
        key: str,
        destination: str | os.PathLike[str],
        *,
        expected_sha256: str | None = None,
    ) -> int:
        """Write an object into a file and return its size

        The data goes to a temporary file next to ``destination``, which is
        replaced when the download is complete (and has the hash
        ``expected_sha256``, if given): a failed download leaves
        ``destination`` as it was.
        """

        destination = Path(destination)
        temporary = destination.with_name(destination.name + ".part")
        written = 0
        try:
            response = self._request("GET", key, stream=True)
            expected = response.headers.get("content-length")
            digest = hashlib.sha256()
            with temporary.open("wb") as file:
                for chunk in response.iter_content(CHUNK):
                    file.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
            if expected is not None and written != int(expected):
                raise RemoteResponseError(
                    f"Download of {key} is incomplete: {written} of "
                    f"{expected} bytes"
                )
            if expected_sha256 and digest.hexdigest() != expected_sha256:
                raise RemoteResponseError(
                    f"Download of {key} is damaged: its SHA-256 is not "
                    f"{expected_sha256}"
                )
            temporary.replace(destination)
        except requests.exceptions.RequestException as error:
            raise HostNotFoundError(
                f"Download of {key} failed: {error}"
            ) from error
        finally:
            temporary.unlink(missing_ok=True)
        return written

    # -- Upload ---------------------------------------------------------------

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
        if_match: str | None = None,
        if_none_match: bool = False,
    ) -> str | None:
        """Upload a small object and return its ETag"""

        response = self._request(
            "PUT",
            key,
            headers=_put_headers(
                content_type, metadata, if_match, if_none_match
            ),
            data=data,
        )
        return _unquote_etag(response.headers.get("etag"))

    def upload_file(
        self,
        key: str,
        path: str | os.PathLike[str],
        *,
        sha256: str | None = None,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
        if_match: str | None = None,
        if_none_match: bool = False,
    ) -> str | None:
        """Upload a file and return its ETag

        A file larger than the multipart threshold is uploaded in parts (each
        part is tried three times). ``sha256`` is the hash of the file as hex
        text; without it the file is read once to compute it, since the
        requests are signed with the hash of their body.
        """

        path = Path(path)
        size = path.stat().st_size
        headers = _put_headers(content_type, metadata, if_match, if_none_match)
        if size > self.target.multipart_threshold:
            return self._upload_parts(key, path, size, headers)
        sha256 = sha256 or file_sha256(path)
        with path.open("rb") as file:
            response = self._request(
                "PUT", key, headers=headers, data=file, payload_hash=sha256
            )
        return _unquote_etag(response.headers.get("etag"))

    def _upload_parts(
        self, key: str, path: Path, size: int, headers: dict[str, str]
    ) -> str | None:
        part_size = max(self.target.part_size, MIN_PART_SIZE)
        started = self._request(
            "POST", key, query={"uploads": ""}, headers=headers
        )
        upload_id = _text(_xml(started.content), "UploadId")
        if not upload_id:
            raise RemoteResponseError("No upload ID for the multipart upload")
        etags: list[tuple[int, str]] = []
        try:
            with path.open("rb") as file:
                for number in range(
                    1, (size + part_size - 1) // part_size + 1
                ):
                    part = file.read(part_size)
                    etags.append(
                        (
                            number,
                            self._upload_part(key, upload_id, number, part),
                        )
                    )
            body = (
                "<CompleteMultipartUpload>"
                + "".join(
                    f"<Part><PartNumber>{number}</PartNumber>"
                    f"<ETag>{etag}</ETag></Part>"
                    for number, etag in etags
                )
                + "</CompleteMultipartUpload>"
            ).encode()
            response = self._request(
                "POST", key, query={"uploadId": upload_id}, data=body
            )
            # Some servers answer 200 with an error in the body
            root = _xml(response.content)
            if _local(root.tag) == "Error":
                raise RemoteResponseError(
                    _text(root, "Message") or "Multipart upload failed",
                    code=_text(root, "Code"),
                )
            return _unquote_etag(_text(root, "ETag"))
        except BaseException:
            try:
                self._request(
                    "DELETE",
                    key,
                    query={"uploadId": upload_id},
                    expected=(200, 204, 404),
                )
            except Exception:
                logger.warning("Could not abort the upload %s", upload_id)
            raise

    def _upload_part(
        self, key: str, upload_id: str, number: int, part: bytes
    ) -> str:
        last: Exception | None = None
        for attempt in range(3):
            try:
                response = self._request(
                    "PUT",
                    key,
                    query={"partNumber": str(number), "uploadId": upload_id},
                    data=part,
                )
                etag = response.headers.get("etag")
                if etag:
                    return etag
                raise RemoteResponseError("A part was stored without ETag")
            except (HostNotFoundError, RemoteResponseError) as error:
                last = error
                logger.warning(
                    "Part %s of %s failed (attempt %s): %s",
                    number,
                    key,
                    attempt + 1,
                    error,
                )
        assert last is not None
        raise last

    def delete_object(self, key: str) -> None:
        """Delete an object (no error if it does not exist)"""

        self._request("DELETE", key, expected=(200, 204, 404))


# -- Functions ----------------------------------------------------------------


def file_sha256(path: str | os.PathLike[str]) -> str:
    """SHA-256 of a file as hex text (read in chunks)"""

    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        while chunk := file.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _put_headers(
    content_type: str,
    metadata: dict[str, str] | None,
    if_match: str | None,
    if_none_match: bool,
) -> dict[str, str]:
    headers = {"content-type": content_type}
    for name, value in (metadata or {}).items():
        headers[f"{META_PREFIX}{name}"] = value
    if if_match:
        headers["if-match"] = f'"{if_match}"'
    if if_none_match:
        headers["if-none-match"] = "*"
    return headers


def _unquote_etag(etag: str | None) -> str | None:
    return etag.strip('"') if etag else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml(content: bytes) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as error:
        raise RemoteResponseError(
            "The server did not answer with XML"
        ) from error


def _children(root: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in root if _local(child.tag) == name]


def _text(root: ET.Element, name: str) -> str | None:
    for child in root:
        if _local(child.tag) == name:
            return child.text
    return None


def _error_of(response: requests.Response) -> Exception:
    """The exception for an error response of S3"""

    code = message = None
    try:
        root = ET.fromstring(response.content)
        code, message = _text(root, "Code"), _text(root, "Message")
    except ET.ParseError:
        pass
    status = response.status_code
    text = f"{status} {code or response.reason}: {message or ''}".strip()
    if status in (401, 403) or code in {
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "AccessDenied",
    }:
        return AuthorizationError(text)
    if status == 404 or code in {"NoSuchKey", "NoSuchBucket"}:
        return ObjectNotFoundError(text)
    if status in (409, 412) or code in {
        "PreconditionFailed",
        "ConditionalRequestConflict",
    }:
        return ConflictError(text)
    return RemoteResponseError(text, status=status, code=code)
