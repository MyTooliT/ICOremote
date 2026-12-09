"""The saved target of an application"""

from pathlib import Path

from pytest import raises

from icoremote.errors import NotConfiguredError
from icoremote.s3.client import S3Credentials
from icoremote.target import TargetFile

CONNECTION = {"endpoint": "http://127.0.0.1:1", "bucket": "b"}


def test_without_target_or_keys(tmp_path: Path) -> None:
    """Both are needed"""

    target = TargetFile(tmp_path)
    with raises(NotConfiguredError):
        target.store()
    target.save(CONNECTION)
    with raises(NotConfiguredError):
        target.store()


def test_store_is_cached_until_something_changes(tmp_path: Path) -> None:
    """Same store while target and keys are the same"""

    target = TargetFile(tmp_path)
    target.save(CONNECTION)
    target.credentials.save_s3(S3Credentials("AKIAEXAMPLE1", "s" * 40))

    first = target.store()

    assert target.store() is first
    target.save({**CONNECTION, "bucket": "other"})
    assert target.store() is not first


def test_secret_is_refused_in_the_target(tmp_path: Path) -> None:
    """Keys do not go into the target file"""

    with raises(ValueError):
        TargetFile(tmp_path).save({**CONNECTION, "secret_access_key": "x"})


def test_invalid_target_is_refused(tmp_path: Path) -> None:
    """The same validation as the dataspace configuration"""

    with raises(ValueError):
        TargetFile(tmp_path).save({"endpoint": "x"})
