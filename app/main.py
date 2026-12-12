"""Entry point: the UI/API server and the MCP server, in one process and one event loop.

UI_PORT (LAN only): web UI + /api.  MCP_PORT (the only port to expose publicly): /mcp + OAuth.
"""

from __future__ import annotations

import asyncio
import logging
import os

import uvicorn
from fastapi import FastAPI

from . import api, service, ui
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


def check_data_dir() -> None:
    """Fail with a readable message instead of SQLite's "unable to open database file"."""
    d = settings.data_dir
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SystemExit(f"Can't create DATA_DIR {d}: {exc}") from exc
    if not os.access(d, os.W_OK | os.X_OK):
        who = f"uid {os.getuid()}, gid {os.getgid()}" if hasattr(os, "getuid") else "this user"
        raise SystemExit(
            f"DATA_DIR {d} isn't writable by {who}. The container was started as that user "
            f"(`user:` in compose / --user), so it couldn't fix ownership itself. Remove that and "
            f"set PUID/PGID instead, or chown the host folder mounted at {d} to {who}."
        )


async def serve() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    check_data_dir()
    get_engine()  # create the tables up front
    provs = service.list_providers()
    for p in provs:
        if p["mode"] == "fake":
            log.warning("%s: using the in-memory demo catalog (nothing is saved to it)", p["label"])
        elif p["connected"]:
            log.info("%s: %s", p["label"], p.get("account") or p.get("file") or p.get("url"))
    if not any(p["connected"] for p in provs):
        log.warning("No music service is connected; connect one on the web UI "
                    "(:%s/ytm, /spotify or /plex)", settings.ui_port)
    else:
        log.info("Default provider: %s", next(p["label"] for p in provs if p["default"]))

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
