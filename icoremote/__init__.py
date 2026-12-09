"""ICOremote: upload, update and download of recordings for remote targets.

The interface is ``icoremote.store.RemoteStore``; the backends are in
``icoremote.trident`` (and, later, ``icoremote.s3``). The package never opens a
recording: the application extracts the metadata (with ICOschema) and passes
it in.
"""

from icoremote.store import Capabilities, RemoteObject, RemoteStore

__all__ = ["Capabilities", "RemoteObject", "RemoteStore"]
