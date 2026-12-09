# Architecture

| Module | Content |
|---|---|
| `icoremote/store.py` | `RemoteStore` (the interface of a backend), `Capabilities`, `RemoteObject` |
| `icoremote/trident/connection.py` | Bearer-token connection (login, refresh, retry). Moved from `icoapi/models/cloud.py` without a change |
| `icoremote/trident/client.py` | `StorageClient`: the Trident backend (register, list, presigned PUT) with its data classes. Moved from `icoapi/models/trident.py`; the `RemoteStore` methods (`list_objects`, `upload`, `replace`, `download`, `capabilities`) are additions that call the old methods |
| `icoremote/testing/fake_trident.py` | Fake Trident server that records every request (used by the tests here and by the golden tests of ICOapi) |

## Rules

- The only dependency is `requests` (edge devices).
- No recording is opened here (ICOschema in the application).
- `icoremote/trident` keeps what ICOapi did: the requests Trident receives are
  pinned by the golden tests in ICOapi (`test/golden/trident`). The two
  classes `AuthorizationError`, `HostNotFoundError` and `PresignError` exist
  in `connection.py` and in `client.py` on purpose: which one reaches which
  handler is part of the pinned behavior and is changed in a separate step.
