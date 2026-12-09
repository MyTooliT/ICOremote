# ICOremote

Upload, update and download of recordings for a remote target: Trident today,
S3-compatible storage next. A small library: its only dependency is
`requests`, so it can be embedded in ICOapi on an edge device. It never opens
a recording; the application extracts the metadata with ICOschema and passes
it in.

```python
from icoremote import RemoteStore
from icoremote.trident import StorageClient

store: RemoteStore = StorageClient(service, username, password, domain)
store.authenticate()
objects = store.list_objects()
store.upload("measurement.hdf5", "measurement.hdf5", metadata)
```

See `ARCHITECTURE.md` for the modules.

## Development

```
just setup   # uv sync
just test    # check (ruff, mypy), then the tests
```

## Service (container)

`icoremote[service]` adds `icoremote-service`, the same `/api/v1/remote/*`
routes as ICOapi as a small FastAPI app, for hosts without a workspace
backend. Settings (environment): `ICOREMOTE_DATA_DIR` (`/data`),
`ICOREMOTE_FILES_DIR` (`/files`), `ICOREMOTE_HOST` (`127.0.0.1`),
`ICOREMOTE_PORT` (`33240`), `ICOREMOTE_TOKEN` (bearer token of every route but
`/health`). Listening beyond loopback without a token is refused unless
`ICOREMOTE_ALLOW_OPEN=1`. Without ICOschema (`icoremote[index]`) the index of
a recording holds only its size. `docker compose up` starts it
(see `compose.yaml`).
