"""Errors of the S3 backend and of the shared helpers

The Trident backend keeps its own error classes (``icoremote.trident``): which
class reaches which handler is part of the behavior ICOapi pins.
"""


class RemoteError(Exception):
    """Base class of the errors of a remote target"""


class HostNotFoundError(RemoteError):
    """The server cannot be reached (DNS, connection, TLS, timeout)"""


class AuthorizationError(RemoteError):
    """The server does not accept the credentials or denies the action"""


class ObjectNotFoundError(RemoteError):
    """The bucket or the object does not exist"""


class ConflictError(RemoteError):
    """A precondition failed (the object changed since it was read)"""


class RemoteResponseError(RemoteError):
    """The server answered with an error or with something unexpected"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code


class NotConfiguredError(RemoteError):
    """There is no target, or it has no (valid) target or credentials"""
