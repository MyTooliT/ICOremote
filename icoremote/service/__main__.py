"""``icoremote-service`` or ``python -m icoremote.service``"""

import sys


def main() -> int:
    """Start the service with the settings of the environment"""

    import uvicorn  # noqa: PLC0415

    from icoremote.service.app import create_app  # noqa: PLC0415
    from icoremote.service.settings import Settings  # noqa: PLC0415

    try:
        settings = Settings.from_environment()
        app = create_app(settings)
    except ValueError as error:
        print(f"icoremote-service: {error}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=settings.host, port=settings.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
