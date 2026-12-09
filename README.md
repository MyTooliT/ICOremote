# ICOremote

Upload, update and download of recordings to a remote target: Trident or
S3-compatible storage (AWS, Hetzner, Garage, RustFS, ...).

The library's only dependency is `requests`, so it runs on edge devices. It
never opens a recording: the application extracts the index with
[ICOschema](https://github.com/ift-tuwien/ICOschema) and passes it in.

```python
from icoremote import RemoteStore
from icoremote.trident import StorageClient

store: RemoteStore = StorageClient(service, username, password, domain)
store.authenticate()
objects = store.list_objects()
store.upload("measurement.hdf5", "measurement.hdf5", metadata)
```

`icoremote.s3.S3Store` implements the same `RemoteStore` interface for S3. See
`ARCHITECTURE.md` for the modules.

## Service

`icoremote[service]` installs `icoremote-service`, a FastAPI application that
serves the `/api/v1/remote/*` routes (target, credentials, test, files, upload,
update, download) for one folder of recordings. `icoremote[index]` adds ICOschema
for the index of a recording; without it the index holds only the file size.

| Variable | Default | Meaning |
|---|---|---|
| `ICOREMOTE_DATA_DIR` | `/data` | Target, keys (`secrets/`), sync record |
| `ICOREMOTE_FILES_DIR` | `/files` | Recordings to upload and download |
| `ICOREMOTE_HOST` | `127.0.0.1` | Listen address |
| `ICOREMOTE_PORT` | `33240` | Listen port |
| `ICOREMOTE_TOKEN` | none | Bearer token for every route except `/health` |
| `ICOREMOTE_ALLOW_OPEN` | off | Allow a start without token on a non-loopback address |

Without a token the service starts only on a loopback address, or with
`ICOREMOTE_ALLOW_OPEN=1`. `docker compose up` builds and starts the image
(`compose.yaml`, token required).

## Development

```
just setup   # uv sync
just test    # ruff, mypy, then pytest
```

The S3 tests run against real servers (RustFS, SeaweedFS, Garage) in Docker and
are skipped without Docker or with `ICOREMOTE_NO_DOCKER=1`.
