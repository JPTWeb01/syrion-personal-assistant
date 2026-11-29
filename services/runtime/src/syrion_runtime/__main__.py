"""Entry point: ``uv run syrion-runtime``."""

from __future__ import annotations

import uvicorn

from syrion_runtime.api.app import create_app
from syrion_runtime.logging_setup import configure_logging
from syrion_runtime.settings import get_settings


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        server_header=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
