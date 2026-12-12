"""Entry point: the UI/API server and the MCP server, in one process and one event loop.

UI_PORT (LAN only): web UI + /api.  MCP_PORT (the only port to expose publicly): /mcp + OAuth.
"""

from __future__ import annotations

import asyncio
import logging
import os

import uvicorn
from fastapi import FastAPI

from . import api, ui
from .config import settings
from .db import get_engine

log = logging.getLogger("playlistr")


def create_ui_app() -> FastAPI:
    app = FastAPI(title="Playlistr", docs_url="/api/docs", openapi_url="/api/openapi.json")
    api.install_error_handlers(app)
    app.include_router(api.router)
    app.include_router(ui.router)
    return app


def create_mcp_app():
    from .mcp_server import create_mcp

    return create_mcp().http_app(path="/mcp")


async def serve() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_engine()  # create the data dir and tables up front
    if settings.ytm_fake:
        log.warning("YTM_FAKE=1: using the in-memory fake YouTube Music (nothing is saved to YTM)")
    elif not settings.resolved_ytm_auth_file.exists():
        log.warning("No YouTube Music auth at %s; matching will fail until it exists (see README)",
                    settings.resolved_ytm_auth_file)

    host = os.environ.get("HOST", "0.0.0.0")
    servers = [uvicorn.Server(uvicorn.Config(create_ui_app(), host=host, port=settings.ui_port))]
    if settings.mcp_enabled:
        servers.append(
            uvicorn.Server(uvicorn.Config(create_mcp_app(), host=host, port=settings.mcp_port))
        )
    log.info("UI on :%s%s", settings.ui_port,
             f", MCP on :{settings.mcp_port}/mcp" if settings.mcp_enabled else " (MCP disabled)")
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
