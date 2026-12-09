# Architecture

| Module | Content |
|---|---|
| `icoremote/store.py` | `RemoteStore` (the interface of a backend), `Capabilities`, `RemoteObject` |
| `icoremote/trident/connection.py` | Bearer-token connection (login, refresh, retry). Moved from `icoapi/models/cloud.py` without a change |
| `icoremote/trident/client.py` | `StorageClient`: the Trident backend (register, list, presigned PUT) with its data classes. Moved from `icoapi/models/trident.py`; the `RemoteStore` methods (`list_objects`, `upload`, `replace`, `download`, `capabilities`) are additions that call the old methods |
| `icoremote/errors.py` | Errors of the S3 backend and the shared helpers (`HostNotFoundError`, `AuthorizationError`, `ObjectNotFoundError`, `ConflictError`, `RemoteResponseError`). The Trident backend keeps its own classes |
| `icoremote/s3/sigv4.py` | AWS Signature V4 (stdlib only), checked against the examples of the AWS documentation |
| `icoremote/s3/client.py` | `S3Client`: list (paged), head, streaming download (temp file, SHA-256 check), upload (multipart above a threshold, retry per part), delete; `S3Target`, `S3Credentials`. Path-style addressing by default |
| `icoremote/s3/store.py` | `S3Store` (`RemoteStore`): recordings plus `.index/<name>.json` (index of ICOschema, size, SHA-256), conditional replace (`If-Match`), index listing with change detection by ETag, `test()` (what the credentials may do) |
| `icoremote/secrets.py` | `CredentialStore`: credentials in a `0600` file apart from the configuration, environment override, `describe()` without the secret |
| `icoremote/config.py` | Validation and reading of the S3 `connection` section (schema 2.0.0) |
| `icoremote/testing/fake_trident.py` | Fake Trident server that records every request (used by the tests here and by the golden tests of ICOapi) |

## Rules

- The only dependency is `requests` (edge devices).
- No recording is opened here (ICOschema in the application).
- `icoremote/trident` keeps what ICOapi did: the requests Trident receives are
  pinned by the golden tests in ICOapi (`test/golden/trident`). The two
  classes `AuthorizationError`, `HostNotFoundError` and `PresignError` exist
  in `connection.py` and in `client.py` on purpose: which one reaches which
  handler is part of the pinned behavior and is changed in a separate step.

## Tests

`test/test_s3_*.py` run against real S3 servers in Docker (RustFS, SeaweedFS
and Garage, see `test/conftest.py`), not against a mock; they are skipped
without Docker (`ICOREMOTE_NO_DOCKER=1` skips them on purpose). MinIO no
longer publishes images. Nothing was run against Hetzner Object Storage; Garage (a small self-hosted store of a different
design) stands in for "any S3-compatible service".
