# -- Settings ------------------------------------------------------------------

# Use latest version of PowerShell on Windows
set windows-shell := ["pwsh.exe", "-NoLogo", "-Command"]

# -- Recipes -------------------------------------------------------------------

# Setup Python environment
[group('setup')]
setup:
	uv venv --allow-existing
	uv sync

# Check code: formatting, linting and types; optionally only the given files
[group('lint')]
check *files: setup
	uv run ruff format --check {{ if files == "" { "." } else { files } }}
	uv run ruff check {{ if files == "" { "." } else { files } }}
	uv run mypy {{ if files == "" { "." } else { files } }}

# Format code and apply safe lint fixes
[group('lint')]
fix: setup
	uv run ruff format
	uv run ruff check --fix

# Run hardware-independent tests (this is what CI and `release` run)
[default]
[group('test')]
test *options: check
	uv run pytest -m "not hardware" {{options}}

# Run only the hardware tests (never run in CI)
[group('test')]
test-hardware *options: check
	uv run pytest -m hardware {{options}}

# Release new version: `just release 1.2.3` (see scripts/release.py)
[group('release')]
release version:
	uv run scripts/release.py {{version}}
