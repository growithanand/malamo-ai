"""The hosted workspace: shared password, allowed host and start-up guard."""

from pathlib import Path

import pytest

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"


def hosted(tmp_path, **kw):
    app = web.create_app(
        FIXTURES,
        tmp_path / "history.sqlite",
        allowed_hosts=["malamo.example"],
        access_password="s3cret",
        **kw,
    )
    return VisitorClient(app, base_url="https://malamo.example")


def test_hosted_workspace_requires_the_shared_password(tmp_path):
    with hosted(tmp_path) as client:
        assert client.get("/healthz").text == "ok"
        denied = client.get("/api/config")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"].startswith("Basic")
        assert client.get("/api/config", auth=("x", "wrong")).status_code == 401
        assert client.get("/", auth=("anyone", "s3cret")).status_code == 200
        allowed = client.get("/api/config", auth=("anyone", "s3cret"))
        assert allowed.status_code == 200


def test_hosted_workspace_accepts_same_origin_writes_over_https(tmp_path):
    with hosted(tmp_path) as client:
        client.auth = ("anyone", "s3cret")
        response = client.post(
            "/api/reports",
            json={"kind": "research", "report": {}},
            headers={"Origin": "https://malamo.example"},
            auth=("anyone", "s3cret"),
        )
        # Reaches validation, so the origin and password checks passed.
        assert response.status_code == 422


def test_unlisted_hosts_are_rejected_before_the_password(tmp_path):
    app = web.create_app(FIXTURES, tmp_path / "history.sqlite", access_password="p")
    with VisitorClient(app, base_url="https://other.example") as client:
        assert client.get("/healthz").text == "ok"
        assert client.get("/api/config", auth=("x", "p")).status_code == 400


def test_public_bind_requires_a_password(monkeypatch):
    monkeypatch.delenv("MALAMO_ACCESS_PASSWORD", raising=False)
    with pytest.raises(SystemExit):
        web.main(["--host", "0.0.0.0"])
