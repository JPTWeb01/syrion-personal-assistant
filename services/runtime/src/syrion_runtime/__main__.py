"""Entry points: ``uv run syrion-runtime``, and ``syrion-background`` with no window (ADR-0060)."""

from __future__ import annotations

import logging

import uvicorn

from syrion_runtime.api.app import create_app
from syrion_runtime.desktop.background import LOG_FILE, quiet_streams, watch_for_quit
from syrion_runtime.logging_setup import configure_logging
from syrion_runtime.settings import Settings, get_settings
from syrion_runtime.storage.backup import runtime_running
from syrion_runtime.storage.database import ensure_data_dir

log = logging.getLogger(__name__)


def serve(settings: Settings) -> None:
    """Run the server until Ctrl+C or ``syrion runtime quit``."""
    ensure_data_dir(settings.data_dir)
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings),
            host=settings.host,
            port=settings.port,
            log_config=None,
            server_header=False,
            proxy_headers=False,
        )
    )

    def close() -> None:
        server.should_exit = True

    stop_watching = watch_for_quit(settings.data_dir, close)
    try:
        server.run()
    finally:
        stop_watching()


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    serve(settings)


def background_main() -> int:
    """``syrion-background``: the runtime with no console, for start at sign-in."""
    quiet_streams()
    settings = get_settings()
    ensure_data_dir(settings.data_dir)
    configure_logging(settings.log_level, settings.data_dir / LOG_FILE)
    if runtime_running(settings.host, settings.port):
        log.info("Not started: something already listens on %s:%s", settings.host, settings.port)
        return 0
    try:
        serve(settings)
    except Exception:
        log.exception("The runtime stopped with an error")
        return 1
    return 0


if __name__ == "__main__":
    main()
