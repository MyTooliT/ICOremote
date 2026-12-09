"""The application of the container"""

# -- Imports ------------------------------------------------------------------

from fastapi import Depends, FastAPI

from icoremote.service.router import Hooks, create_router, token_guard
from icoremote.service.settings import Settings
from icoremote.sync import SyncRecord
from icoremote.target import TargetFile

API_PREFIX = "/api/v1"
API_LEVEL = 1
"""Level of this API (a client may refuse a lower one)"""

# -- Functions ----------------------------------------------------------------


def create_app(settings: Settings, hooks: Hooks | None = None) -> FastAPI:
    """The service for ``settings`` (``ValueError`` for an open setup)"""

    settings.check()
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app = FastAPI(
        title="ICOremote",
        description="Upload, update and download of recordings to S3 storage",
    )
    chosen = hooks or Hooks(files_dir=lambda: settings.files_dir)
    target = TargetFile(settings.data_dir)
    record = SyncRecord(settings.data_dir / "remote" / "sync.json")
    # For tests and for an application that wants to look at them
    app.state.target = target
    app.state.record = record
    app.state.files_dir = settings.files_dir
    app.include_router(
        create_router(target, record, chosen, settings.token),
        prefix=API_PREFIX,
    )

    @app.get(f"{API_PREFIX}/health")
    def health() -> dict[str, str]:
        """For a program that waits for the service to start"""

        return {"status": "ok"}

    @app.get(
        f"{API_PREFIX}/capabilities",
        dependencies=[Depends(token_guard(settings.token))],
    )
    def capabilities() -> dict[str, object]:
        """What a client asks first: the level of the API (and, with the
        token guard, whether the token is right)"""

        return {
            "api_level": API_LEVEL,
            "remote": True,
            "token_required": settings.token is not None,
        }

    return app
