"""AWS Signature Version 4 for S3-compatible storage (request headers)

A small signer on the standard library, so the package needs no dependency
besides ``requests``. ``sign`` is a pure function (the tests check it against
the examples of the AWS documentation); ``SigV4Auth`` applies it to a
``requests`` request.
"""

# -- Imports ------------------------------------------------------------------

import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import requests

# -- Constants ----------------------------------------------------------------

ALGORITHM = "AWS4-HMAC-SHA256"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

# Headers that are signed besides ``host`` and all ``x-amz-*`` headers
_SIGNED_HEADERS = {
    "content-md5",
    "content-type",
    "if-match",
    "if-none-match",
    "range",
}

# -- Functions ----------------------------------------------------------------


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _quote(text: str) -> str:
    """Percent-encode everything except the unreserved characters"""

    return quote(text, safe="-_.~")


def canonical_query(query: str) -> str:
    """Query string in canonical form (sorted, encoded)"""

    pairs = parse_qsl(query, keep_blank_values=True)
    return "&".join(
        f"{key}={value}"
        for key, value in sorted((_quote(k), _quote(v)) for k, v in pairs)
    )


def sign(
    method: str,
    url: str,
    headers: Mapping[str, str],
    payload_hash: str,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    when: datetime | None = None,
    session_token: str | None = None,
) -> dict[str, str]:
    """Headers to add to a request so that it is signed

    ``headers`` are the headers of the request that are signed (besides the
    ones this function adds: ``x-amz-date``, ``x-amz-content-sha256`` and, with
    a session token, ``x-amz-security-token``). ``payload_hash`` is the
    SHA-256 of the body as hex text or ``UNSIGNED-PAYLOAD``. Returns the added
    headers including ``Authorization``.
    """

    when = when or datetime.now(UTC)
    amz_date = when.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    parts = urlsplit(url)

    added = {"x-amz-date": amz_date, "x-amz-content-sha256": payload_hash}
    if session_token:
        added["x-amz-security-token"] = session_token

    signed = {"host": parts.netloc}
    for name, value in {**headers, **added}.items():
        signed[name.lower()] = " ".join(str(value).split())
    names = sorted(signed)

    canonical_request = "\n".join(
        [
            method.upper(),
            quote(unquote(parts.path) or "/", safe="/-_.~"),
            canonical_query(parts.query),
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            payload_hash,
        ]
    )
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        [
            ALGORITHM,
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    key = _hmac(f"AWS4{secret_key}".encode(), date)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(
        key, to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    added["Authorization"] = (
        f"{ALGORITHM} Credential={access_key}/{scope},"
        f"SignedHeaders={';'.join(names)},Signature={signature}"
    )
    return added


class SigV4Auth(requests.auth.AuthBase):
    """Sign the requests of a ``requests`` session

    The payload hash comes from the header ``x-amz-content-sha256`` of the
    request (the caller sets it: the hash of the body, or ``UNSIGNED-PAYLOAD``
    for HTTPS); without it the body must be empty or in memory.
    """

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        region: str,
        session_token: str | None = None,
    ) -> None:
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region
        self.session_token = session_token

    def __call__(
        self, r: requests.PreparedRequest
    ) -> requests.PreparedRequest:
        assert r.url is not None
        payload_hash = r.headers.pop("x-amz-content-sha256", None)
        if payload_hash is None:
            body = r.body
            if body is None:
                payload_hash = EMPTY_SHA256
            elif isinstance(body, bytes):
                payload_hash = hashlib.sha256(body).hexdigest()
            else:
                raise ValueError(
                    "A streamed body needs the header x-amz-content-sha256"
                )
        signed = {
            name: value
            for name, value in r.headers.items()
            if name.lower().startswith("x-amz-")
            or name.lower() in _SIGNED_HEADERS
        }
        r.headers.update(
            sign(
                r.method or "GET",
                r.url,
                signed,
                str(payload_hash),
                access_key=self.access_key,
                secret_key=self.secret_key,
                region=self.region,
                session_token=self.session_token,
            )
        )
        return r
