"""The ``connection`` section of a target configuration (S3)

The configuration file (``dataspace.yaml``, schema 2.0.0) names the backend:
``connector: s3`` or ``connector: trident``. This module validates and reads
the S3 variant; the Trident variant keeps its own fields (schema 1.0.0).
The credentials may be part of the file (import), but they are stored apart
(``icoremote.secrets``) and never written back.
"""

# -- Imports ------------------------------------------------------------------

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from icoremote.s3.client import MIB, S3Credentials, S3Target

# -- Constants ----------------------------------------------------------------

ADDRESSING = ("path", "virtual")
DEFAULT_REGION = "us-east-1"

# -- Functions ----------------------------------------------------------------


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_s3_connection(connection: Mapping[str, Any]) -> list[str]:
    """What is wrong with the ``connection`` section of an S3 target

    An empty list means it is valid. Disabled connections are not checked.
    """

    if connection.get("enabled") is False:
        return []
    errors = []
    endpoint = connection.get("endpoint")
    if not _text(endpoint):
        errors.append("connection -> endpoint: expected non-empty string")
    else:
        parts = urlsplit(str(endpoint))
        if parts.scheme not in ("http", "https") or not parts.netloc:
            errors.append("connection -> endpoint: expected http(s)://host")
    if not _text(connection.get("bucket")):
        errors.append("connection -> bucket: expected non-empty string")
    for key in ("region", "prefix", "access_key_id", "secret_access_key"):
        value = connection.get(key)
        if value is not None and not isinstance(value, str):
            errors.append(f"connection -> {key}: expected string")
    if bool(connection.get("access_key_id")) != bool(
        connection.get("secret_access_key")
    ):
        errors.append(
            "connection -> access_key_id and secret_access_key: give both "
            "or none"
        )
    addressing = connection.get("addressing", "path")
    if addressing not in ADDRESSING:
        errors.append(
            f"connection -> addressing: expected one of {ADDRESSING}"
        )
    verify = connection.get("verify", True)
    if not isinstance(verify, bool | str):
        errors.append(
            "connection -> verify: expected boolean or CA bundle path"
        )
    return errors


def s3_from_connection(
    connection: Mapping[str, Any],
) -> tuple[S3Target, S3Credentials | None]:
    """Target and (if the file has them) credentials of an S3 connection

    Raises ``ValueError`` with all problems if the section is not valid.
    """

    errors = validate_s3_connection(connection)
    if errors:
        raise ValueError("|".join(errors))
    target = S3Target(
        endpoint=str(connection["endpoint"]).strip().rstrip("/"),
        bucket=str(connection["bucket"]).strip(),
        region=str(connection.get("region") or DEFAULT_REGION).strip(),
        prefix=str(connection.get("prefix") or "").strip("/ "),
        addressing=connection.get("addressing", "path"),
        verify=connection.get("verify", True),
        multipart_threshold=int(
            connection.get("multipart_threshold_mib", 64) * MIB
        ),
        part_size=int(connection.get("part_size_mib", 16) * MIB),
    )
    credentials = None
    if connection.get("access_key_id"):
        credentials = S3Credentials(
            str(connection["access_key_id"]),
            str(connection["secret_access_key"]),
            connection.get("session_token") or None,
        )
    return target, credentials
