import dataclasses

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken
from fastmcp.utilities.authorization import AuthContext

from app import mcp_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def no_auth(monkeypatch):
    monkeypatch.setattr(mcp_server, "settings",
                        dataclasses.replace(mcp_server.settings, mcp_auth="none"))


def _ctx(login):
    token = None if login is None else AccessToken(
        token="t", client_id="c", scopes=[], claims={"login": login}
    )
    return AuthContext(token=token, component=None)


def test_allowlist(monkeypatch):
    monkeypatch.setattr(mcp_server, "settings", dataclasses.replace(
        mcp_server.settings, allowed_github_users=["jamiebclark"]))
    assert mcp_server.allowlist_check(_ctx("JamieBClark"))
    assert not mcp_server.allowlist_check(_ctx("someone-else"))
    assert not mcp_server.allowlist_check(_ctx(""))
    assert not mcp_server.allowlist_check(_ctx(None))


def test_github_auth_requires_settings(monkeypatch):
    monkeypatch.setattr(mcp_server, "settings", dataclasses.replace(
        mcp_server.settings, mcp_auth="github", github_client_id="", public_url=""))
    with pytest.raises(RuntimeError, match="PUBLIC_URL.*GITHUB_CLIENT_ID"):
        mcp_server.create_mcp()


def test_github_auth_builds(monkeypatch):
    monkeypatch.setattr(mcp_server, "settings", dataclasses.replace(
        mcp_server.settings, mcp_auth="github", public_url="https://playlistr.test",
        github_client_id="id", github_client_secret="secret", jwt_signing_key="k" * 40,
        allowed_github_users=["me"]))
    app = mcp_server.create_mcp().http_app(path="/mcp")
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/mcp" in paths and "/auth/callback" in paths


def test_github_auth_rejects_placeholder_url(monkeypatch):
    monkeypatch.setattr(mcp_server, "settings", dataclasses.replace(
        mcp_server.settings, mcp_auth="github", public_url="https://bestof.example.com",
        github_client_id="id", github_client_secret="secret", jwt_signing_key="k" * 40,
        allowed_github_users=["me"]))
    with pytest.raises(RuntimeError, match="placeholder"):
        mcp_server.create_mcp()


@pytest.mark.anyio
async def test_tools_over_mcp(fake, no_auth):
    fake.add_album("Ulcerate", "Cutting the Throat of God")
    async with Client(mcp_server.create_mcp()) as c:
        names = {t.name for t in await c.list_tools()}
        assert names == {
            "list_sources", "find_lists", "get_list", "create_list", "add_entries", "match_list",
            "build_playlist", "set_entry_status", "set_entries_status", "rematch_entry",
            "update_entry", "overlap", "list_providers", "lidarr_status", "send_to_lidarr",
            "pick_lidarr_album",
        }
        assert (await c.call_tool("list_sources", {})).structured_content == {"result": []}

        created = await c.call_tool("create_list", {
            "url": "https://example.com/best", "source": "Example", "title": "Best",
            "entries": [{"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God"},
                        {"rank": 2, "artist": "Nobody", "album": "Nothing"}],
        })
        list_id = created.structured_content["id"]
        report = (await c.call_tool("match_list", {"list_id": list_id})).structured_content
        e1, e2 = report["entries"]
        assert "candidates" not in e1 and "candidates" in e2

        with pytest.raises(ToolError, match="already exists"):
            await c.call_tool("create_list", {
                "url": "https://example.com/best", "source": "Example", "title": "Best", "entries": [],
            })
