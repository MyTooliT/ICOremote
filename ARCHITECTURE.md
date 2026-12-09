# Architecture

| Module | Content |
|---|---|
| `icoremote/store.py` | `RemoteStore` (interface of a backend), `Capabilities`, `RemoteObject` |
| `icoremote/errors.py` | Errors of the S3 backend: `RemoteError`, `HostNotFoundError`, `AuthorizationError`, `ObjectNotFoundError`, `ConflictError`, `NotConfiguredError`, `RemoteResponseError` |
| `icoremote/trident/connection.py` | Bearer-token connection (login, refresh, retry) and the Trident errors (`HostNotFoundError`, `AuthorizationError`, `PresignError`, subclasses of `http.client.HTTPException`) |
| `icoremote/trident/client.py` | `StorageClient`: the Trident backend (register, list, presigned PUT) and its data classes |
| `icoremote/s3/sigv4.py` | AWS Signature V4 (stdlib only), checked against the AWS documentation examples |
| `icoremote/s3/client.py` | `S3Client`: paged list, head, streaming download (temporary file, SHA-256 check), upload (multipart above a threshold, retry per part), delete; `S3Target`, `S3Credentials`. Path-style addressing by default |
| `icoremote/s3/store.py` | `S3Store` (`RemoteStore`): recordings plus `.index/<name>.json` (ICOschema index, size, SHA-256), conditional replace (`If-Match`), index listing with change detection by ETag, `test()` (what the credentials may do) |
| `icoremote/secrets.py` | `CredentialStore`: credentials in a `0600` file apart from the configuration, environment override, `describe()` without the secret |
| `icoremote/config.py` | Validation and reading of the S3 `connection` section (schema 2.0.0) |
| `icoremote/target.py` | `TargetFile`: saved S3 target and keys for an application without `dataspace.yaml` |
| `icoremote/sync.py` | `SyncRecord` (what a remote object looked like at the last upload or download) and `compare()` (status of a file: `not_uploaded`, `up_to_date`, `outdated`, `remote_changed`, `remote_only`, `error`) |
| `icoremote/service/` | The container: `settings.py` (`ICOREMOTE_*`), `router.py` (routes with hooks for folder, index and busy files), `app.py`, `__main__.py` |
| `icoremote/testing/` | `fake_trident.py` (Trident server that records every request) and `s3_server.py` (real S3 servers in Docker) for the tests here and in applications |

## Rules

- The only dependency is `requests`; the service and ICOschema are optional extras.
- No recording is opened here; the application passes the index in.
- What the Trident backend sends is pinned by the golden tests of ICOapi
  (`test/golden/trident`).
- Remote objects are stored as they are. The S3 layout is `<prefix>/<name>` plus
  `<prefix>/.index/<name>.json`.
- Writes are conditional: `If-Match` / `If-None-Match`, plus a HEAD check for
  servers that ignore `If-None-Match` (Garage).

## Tests

`test/test_s3_*.py` and `test/test_service.py` run against real S3 servers in
Docker (RustFS, SeaweedFS, Garage; see `test/conftest.py`), not against a mock.
They are skipped without Docker, and with `ICOREMOTE_NO_DOCKER=1`. MinIO no longer
publishes images. Hetzner Object Storage is untested; Garage stands in for
"any S3-compatible service".
