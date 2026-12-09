# ICOremote

- A library (with an optional container) that uploads, updates and downloads
  recordings to a remote target: Trident or S3-compatible storage.
- No HDF5 code. The package never opens a recording; index extraction and file
  reading go through ICOschema in the application.
- The only dependency is `requests` (ICOapi embeds the package on small
  devices). A new dependency needs a measured reason
  (`scripts/edge_baseline.py` in ICOapi).
- The Trident wire format is fixed by the golden tests of ICOapi
  (`test/golden/trident`).
- Module overview: `ARCHITECTURE.md`.
- Checks: `just test` (ruff, mypy, pytest).
