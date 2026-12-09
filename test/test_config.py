"""The ``connection`` section of an S3 target"""

# -- Imports ------------------------------------------------------------------

from pytest import raises

from icoremote.config import s3_from_connection, validate_s3_connection
from icoremote.s3.client import MIB, S3Credentials, S3Target

# -- Tests --------------------------------------------------------------------

VALID = {
    "enabled": True,
    "connector": "s3",
    "endpoint": "https://fsn1.your-objectstorage.com/",
    "bucket": "recordings",
    "region": "fsn1",
    "prefix": "/site-a/",
    "access_key_id": "AK",
    "secret_access_key": "SK",
}


def test_valid_connection() -> None:
    """Target and credentials are read"""

    assert validate_s3_connection(VALID) == []

    target, credentials = s3_from_connection(VALID)

    assert target == S3Target(
        endpoint="https://fsn1.your-objectstorage.com",
        bucket="recordings",
        region="fsn1",
        prefix="site-a",
        multipart_threshold=64 * MIB,
        part_size=16 * MIB,
    )
    assert credentials == S3Credentials("AK", "SK")


def test_credentials_are_optional() -> None:
    """The file may leave the credentials to the credential store"""

    connection = {k: v for k, v in VALID.items() if "key" not in k}

    _, credentials = s3_from_connection(connection)

    assert credentials is None


def test_disabled_connection_is_not_checked() -> None:
    """Nothing is required when it is off"""

    assert validate_s3_connection({"enabled": False}) == []


def test_errors_are_listed() -> None:
    """Every problem is reported"""

    errors = validate_s3_connection(
        {
            "enabled": True,
            "endpoint": "ftp://x",
            "addressing": "dns",
            "access_key_id": "AK",
        }
    )

    assert len(errors) == 4
    assert any("endpoint" in e for e in errors)
    assert any("bucket" in e for e in errors)
    assert any("addressing" in e for e in errors)
    assert any("give both" in e for e in errors)
    with raises(ValueError, match="bucket"):
        s3_from_connection({"enabled": True, "endpoint": "https://x"})
