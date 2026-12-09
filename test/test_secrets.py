"""Credential storage"""

# -- Imports ------------------------------------------------------------------

import json
import os
import stat
from pathlib import Path

from pytest import mark

from icoremote.s3.client import S3Credentials
from icoremote.secrets import CredentialStore

# -- Tests --------------------------------------------------------------------


def test_nothing_stored(tmp_path: Path) -> None:
    """A new store has no credentials"""

    store = CredentialStore(tmp_path / "secrets", environ={})

    assert store.load_s3() is None
    assert store.describe() == {"configured": False}


def test_save_load_describe_clear(tmp_path: Path) -> None:
    """Round trip; the description never holds the secret"""

    store = CredentialStore(tmp_path / "secrets", environ={})

    store.save_s3(S3Credentials("AKIAEXAMPLEKEY1234", "the-secret", "tok"))

    loaded = store.load_s3()
    assert loaded == S3Credentials("AKIAEXAMPLEKEY1234", "the-secret", "tok")
    description = store.describe()
    assert description == {
        "configured": True,
        "access_key_id_hint": "AK…1234",
        "source": "file",
        "session_token": True,
    }
    assert "the-secret" not in json.dumps(description)
    assert "the-secret" not in repr(loaded)

    store.clear()
    assert store.load_s3() is None


@mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_file_is_private(tmp_path: Path) -> None:
    """Only the user can read the file and its folder"""

    store = CredentialStore(tmp_path / "secrets", environ={})

    store.save_s3(S3Credentials("key", "secret"))

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    assert [p.name for p in store.directory.iterdir()] == ["credentials.json"]


def test_environment_overrides_the_file(tmp_path: Path) -> None:
    """Environment variables win"""

    store = CredentialStore(
        tmp_path,
        environ={
            "ICOREMOTE_S3_ACCESS_KEY_ID": "env-key",
            "ICOREMOTE_S3_SECRET_ACCESS_KEY": "env-secret",
        },
    )
    store.save_s3(S3Credentials("file-key", "file-secret"))

    assert store.load_s3() == S3Credentials("env-key", "env-secret")
    assert store.describe()["source"] == "environment"


def test_damaged_file_is_no_credentials(tmp_path: Path) -> None:
    """A file that is not JSON does not crash"""

    store = CredentialStore(tmp_path, environ={})
    store.path.write_text("not json")

    assert store.load_s3() is None
