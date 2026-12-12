"""Runtime configuration, read once from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [p.strip().lower() for p in raw.split(",") if p.strip()]


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "/data")))

    # YouTube Music
    ytm_auth_file: Path | None = field(
        default_factory=lambda: Path(p) if (p := os.environ.get("YTM_AUTH_FILE")) else None
    )
    ytm_fake: bool = field(default_factory=lambda: _bool("YTM_FAKE"))
    ytm_request_delay: float = field(
        default_factory=lambda: float(os.environ.get("YTM_REQUEST_DELAY", "0.4"))
    )
    playlist_privacy: str = field(
        default_factory=lambda: os.environ.get("PLAYLIST_PRIVACY", "PRIVATE").upper()
    )

    # Spotify (PKCE login from the web UI; the client id can also be entered there)
    spotify_client_id: str = field(default_factory=lambda: os.environ.get("SPOTIFY_CLIENT_ID", ""))
    spotify_redirect_uri: str = field(
        default_factory=lambda: os.environ.get("SPOTIFY_REDIRECT_URI", "")
    )
    spotify_fake: bool = field(default_factory=lambda: _bool("SPOTIFY_FAKE"))

    # Plex (URL and token can also be entered in the web UI)
    plex_url: str = field(default_factory=lambda: os.environ.get("PLEX_URL", "").rstrip("/"))
    plex_token: str = field(default_factory=lambda: os.environ.get("PLEX_TOKEN", ""))
    # Music libraries to search, by name; empty = every music library on the server.
    plex_libraries: list[str] = field(default_factory=lambda: _list("PLEX_LIBRARIES"))
    plex_fake: bool = field(default_factory=lambda: _bool("PLEX_FAKE"))

    # Which provider pages and tools use when none is given: ytm, spotify or plex.
    # Empty = the first connected one.
    default_provider: str = field(
        default_factory=lambda: os.environ.get("DEFAULT_PROVIDER", "").strip().lower()
    )

    # Matching thresholds (0-100)
    auto_match_threshold: float = field(
        default_factory=lambda: float(os.environ.get("AUTO_MATCH_THRESHOLD", "85"))
    )
    review_threshold: float = field(
        default_factory=lambda: float(os.environ.get("REVIEW_THRESHOLD", "60"))
    )

    # Ports
    ui_port: int = field(default_factory=lambda: int(os.environ.get("UI_PORT", "8080")))
    mcp_port: int = field(default_factory=lambda: int(os.environ.get("MCP_PORT", "8081")))
    mcp_enabled: bool = field(default_factory=lambda: _bool("MCP_ENABLED", True))

    # MCP auth (GitHub OAuth). If MCP_AUTH=none the MCP server runs without auth:
    # only do that for local testing, never behind a public reverse proxy.
    mcp_auth: str = field(default_factory=lambda: os.environ.get("MCP_AUTH", "github").lower())
    public_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_URL", "").rstrip("/"))
    github_client_id: str = field(default_factory=lambda: os.environ.get("GITHUB_CLIENT_ID", ""))
    github_client_secret: str = field(
        default_factory=lambda: os.environ.get("GITHUB_CLIENT_SECRET", "")
    )
    allowed_github_users: list[str] = field(default_factory=lambda: _list("ALLOWED_GITHUB_USERS"))
    jwt_signing_key: str = field(default_factory=lambda: os.environ.get("JWT_SIGNING_KEY", ""))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bestof.db"

    @property
    def resolved_ytm_auth_file(self) -> Path:
        return self.ytm_auth_file or (self.data_dir / "browser.json")

    @property
    def resolved_spotify_redirect_uri(self) -> str:
        # Spotify only allows http for loopback addresses, and not "localhost".
        return self.spotify_redirect_uri or f"http://127.0.0.1:{self.ui_port}/spotify/callback"


settings = Settings()
