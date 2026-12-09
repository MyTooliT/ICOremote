"""The signer against the examples of the AWS documentation (S3, signature
version 4, header authentication)"""

# -- Imports ------------------------------------------------------------------

from datetime import UTC, datetime

import requests

from icoremote.s3.sigv4 import EMPTY_SHA256, SigV4Auth, canonical_query, sign

# -- Constants ----------------------------------------------------------------

ACCESS = "AKIAIOSFODNN7EXAMPLE"
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
WHEN = datetime(2013, 5, 24, tzinfo=UTC)


def signature_of(added: dict[str, str]) -> str:
    """Signature in the ``Authorization`` header"""

    return added["Authorization"].rsplit("Signature=", 1)[1]


# -- Tests --------------------------------------------------------------------


def test_get_object() -> None:
    """GET Object with a range header"""

    added = sign(
        "GET",
        "https://examplebucket.s3.amazonaws.com/test.txt",
        {"Range": "bytes=0-9"},
        EMPTY_SHA256,
        access_key=ACCESS,
        secret_key=SECRET,
        region="us-east-1",
        when=WHEN,
    )

    assert added["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/"
        "us-east-1/s3/aws4_request,"
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date,"
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_put_object() -> None:
    """PUT Object with a storage class and a ``Date`` header"""

    payload = (
        "44ce7dd67c959e0d3524ffac1771dfbba87d2b6b4b4e99e42034a8b803f8b072"
    )
    added = sign(
        "PUT",
        "https://examplebucket.s3.amazonaws.com/test%24file.text",
        {
            "Date": "Fri, 24 May 2013 00:00:00 GMT",
            "x-amz-storage-class": "REDUCED_REDUNDANCY",
        },
        payload,
        access_key=ACCESS,
        secret_key=SECRET,
        region="us-east-1",
        when=WHEN,
    )

    assert signature_of(added) == (
        "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"
    )


def test_get_bucket_lifecycle() -> None:
    """A query parameter without value"""

    added = sign(
        "GET",
        "https://examplebucket.s3.amazonaws.com/?lifecycle",
        {},
        EMPTY_SHA256,
        access_key=ACCESS,
        secret_key=SECRET,
        region="us-east-1",
        when=WHEN,
    )

    assert signature_of(added) == (
        "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"
    )


def test_list_objects() -> None:
    """Several query parameters (sorted)"""

    added = sign(
        "GET",
        "https://examplebucket.s3.amazonaws.com/?max-keys=2&prefix=J",
        {},
        EMPTY_SHA256,
        access_key=ACCESS,
        secret_key=SECRET,
        region="us-east-1",
        when=WHEN,
    )

    assert signature_of(added) == (
        "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"
    )


def test_canonical_query_encodes_and_sorts() -> None:
    """Keys and values are encoded, then sorted"""

    assert canonical_query("prefix=a b/c&list-type=2&x=") == (
        "list-type=2&prefix=a%20b%2Fc&x="
    )


def test_session_token_is_signed() -> None:
    """A session token adds a signed header"""

    added = sign(
        "GET",
        "https://bucket.example.com/",
        {},
        EMPTY_SHA256,
        access_key=ACCESS,
        secret_key=SECRET,
        region="eu",
        when=WHEN,
        session_token="token",
    )

    assert added["x-amz-security-token"] == "token"
    assert "x-amz-security-token" in added["Authorization"]


def test_auth_signs_a_request() -> None:
    """The ``requests`` hook adds the headers of an empty request"""

    request = requests.Request(
        "GET",
        "https://bucket.example.com/key",
        auth=SigV4Auth(ACCESS, SECRET, "eu"),
    ).prepare()

    assert request.headers["x-amz-content-sha256"] == EMPTY_SHA256
    assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    assert "x-amz-date" in request.headers
