
import pytest
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.db.base import Base
from app.db.session import get_db


@pytest.fixture
def client(monkeypatch):
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    TestingSessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=test_engine,
    )

    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=test_engine)
    test_engine.dispose()


def test_github_login_redirect(client, monkeypatch):
    from app.api.v1.endpoints import auth

    monkeypatch.setattr(
        auth.settings,
        "GITHUB_CLIENT_ID",
        "test-client-id",
    )

    response = client.get(
        "/api/v1/auth/github/login",
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"].startswith(
        "https://github.com/login/oauth/authorize?"
    )

    params = parse_qs(urlparse(response.headers["location"]).query)

    assert params["client_id"] == ["test-client-id"]
    assert params["redirect_uri"] == [
        auth.settings.GITHUB_REDIRECT_URI
    ]
    assert params["scope"] == ["read:user user:email"]
    assert "state" in params

    assert auth.STATE_COOKIE in response.cookies


def test_github_callback_rejects_invalid_state(client):
    response = client.get(
        "/api/v1/auth/github/callback",
        params={
            "code": "fake-code",
            "state": "invalid-state",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid OAuth state"


def test_me_requires_authentication(client):
    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401


def test_logout_without_session(client):
    response = client.post("/api/v1/auth/logout")

    assert response.status_code == 200
    assert response.json()["message"] == "Logged out successfully"


def test_github_callback_creates_user_and_session(client, monkeypatch):
    from app.api.v1.endpoints import auth
    from app.models.user import User
    from app.models.user_session import UserSession

    class FakeResponse:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            return FakeResponse({"access_token": "fake-access-token"})

        async def get(self, url, **kwargs):
            if url.endswith("/user"):
                return FakeResponse({
                    "id": 123456,
                    "login": "test-user",
                    "email": "test@example.com",
                    "avatar_url": "https://example.com/avatar.png",
                })

            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(auth.httpx, "AsyncClient", FakeAsyncClient)

    response = client.get(
        "/api/v1/auth/github/callback",
        params={
            "code": "fake-code",
            "state": "valid-test-state",
        },
        cookies={
            auth.STATE_COOKIE: "valid-test-state",
        },
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["user"]["github_login"] == "test-user"
    assert auth.SESSION_COOKIE in response.cookies

    me_response = client.get("/api/v1/auth/me")

    assert me_response.status_code == 200
    assert me_response.json()["github_login"] == "test-user"
