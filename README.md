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
