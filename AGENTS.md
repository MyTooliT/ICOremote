Project rules:
- ICOremote is a library (and later an optional container) that uploads,
  updates and downloads recordings to a remote target: Trident or
  S3-compatible storage. 
- **No HDF5 code.** The package never opens a recording. Index extraction and
  all file reading go through ICOschema, in the application that uses this
  package.
- **Edge budget.** ICOapi runs on small devices and embeds this package: the
  only dependency is `requests`. A new dependency needs a measured reason
  (`scripts/edge_baseline.py` in ICOapi) and the maintainers' agreement.
- **The Trident interface does not change.** What ICOapi sends to Trident is
  pinned by the golden tests of ICOapi (`test/golden/trident`). `icoremote/trident`
  moved from ICOapi without a change; clean-ups are separate commits.
- Module overview: `ARCHITECTURE.md`.
