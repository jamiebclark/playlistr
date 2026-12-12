"""The YouTube Music login pasted into the web UI and saved in the database."""

import json

import pytest
from fastapi.testclient import TestClient

from app import service, ytm
from app.main import create_ui_app

# What Firefox's "Copy Request Headers" gives you, as a form post sends it (CRLF).
HEADERS = "\r\n".join([
    "POST /youtubei/v1/browse?prettyPrint=false HTTP/2",
    "Host: music.youtube.com",
    "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
    "Content-Type: application/json",
    "X-Goog-AuthUser: 0",
    "Authorization: SAPISIDHASH 1700000000_abc",
    "Cookie: SAPISID=xyz/abc; __Secure-3PAPISID=xyz/abc; LOGIN_INFO=AFmmF2s",
    "Sec-Fetch-Mode: same-origin",
])


class StubYTM(ytm.FakeYTM):
    """RealYTM without the network: accepts any login, or rejects all of them."""

    reject = False

    def __init__(self, auth: str, delay: float = 0.4) -> None:
        super().__init__()
        self.auth = json.loads(auth)

    def account_name(self) -> str:
        if self.reject:
            raise ytm.YTMError("YouTube Music didn't accept this login: 401")
        return "Jamie (@jamie)"


@pytest.fixture
def stub(fake, monkeypatch):
    StubYTM.reject = False
    monkeypatch.setattr(service, "RealYTM", StubYTM)
    monkeypatch.setattr(ytm, "RealYTM", StubYTM)
    return StubYTM


def test_headers_to_browser_auth():
    auth = json.loads(ytm.browser_auth_from_headers(HEADERS))
    assert auth["cookie"] == "SAPISID=xyz/abc; __Secure-3PAPISID=xyz/abc; LOGIN_INFO=AFmmF2s"
    assert auth["x-goog-authuser"] == "0"
    assert not any("\r" in v for v in auth.values())
    assert "sec-fetch-mode" not in auth and "host" not in auth


def test_headers_without_cookie_are_rejected():
    no_cookie = "\n".join(h for h in HEADERS.split("\r\n") if not h.startswith("Cookie"))
    with pytest.raises(ytm.YTMError, match="cookie"):
        ytm.browser_auth_from_headers(no_cookie)
    with pytest.raises(ytm.YTMError, match="Paste"):
        ytm.browser_auth_from_headers("  \r\n ")
    # ytmusicapi would take these for an OAuth token.
    no_auth = "\n".join(h for h in HEADERS.split("\r\n") if not h.startswith("Authorization"))
    with pytest.raises(ytm.YTMError, match="SAPISIDHASH"):
        ytm.browser_auth_from_headers(no_auth)


def test_connect_saves_and_switches_client(stub):
    status = service.connect_ytm(HEADERS)
    assert status["mode"] == "saved" and status["account"] == "Jamie (@jamie)"
    client = ytm.get_ytm()
    assert isinstance(client, StubYTM) and client.auth["x-goog-authuser"] == "0"

    # A restart loads the saved login from the database.
    ytm.set_ytm(None)
    assert ytm.get_ytm().auth == client.auth

    assert "cookie" not in json.dumps(service.ytm_status()).lower()
    service.disconnect_ytm()
    assert service.ytm_status()["mode"] == "missing"
    with pytest.raises(ytm.YTMError, match="isn.t connected"):
        ytm.get_ytm()


def test_rejected_login_is_not_saved(stub):
    stub.reject = True
    with pytest.raises(service.ServiceError, match="didn't accept"):
        service.connect_ytm(HEADERS)
    assert service.ytm_status()["mode"] != "saved"


def test_ui_and_api(stub):
    client = TestClient(create_ui_app())
    assert "Not connected" in client.get("/ytm").text

    r = client.post("/ytm/connect", data={"headers": "nonsense"}, follow_redirects=True)
    assert "missing" in r.text and "Connected as" not in r.text

    r = client.post("/ytm/connect", data={"headers": HEADERS}, follow_redirects=True)
    assert "Connected as Jamie (@jamie)" in r.text
    assert client.get("/api/health").json()["ytm"] == "saved"
    assert "SAPISID" not in client.get("/ytm").text
    assert "SAPISID" not in client.get("/api/ytm").text

    assert client.put("/api/ytm", json={"headers": "nonsense"}).status_code == 400
    assert client.delete("/api/ytm").json()["mode"] == "missing"
