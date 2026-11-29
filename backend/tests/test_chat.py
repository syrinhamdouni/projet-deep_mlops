import asyncio

from backend.app import main
from backend.app.schemas import ChatMessage, ChatRequest
from fastapi.testclient import TestClient


def test_chat_requires_firebase_bearer_token():
    response = TestClient(main.app).post(
        "/chat",
        json={"messages": [{"role": "user", "content": "Bonjour"}]},
    )

    assert response.status_code == 401


def test_chat_verifies_firebase_token_for_configured_project(monkeypatch):
    seen = {}

    def verify(token, request, audience):
        seen.update(token=token, audience=audience)
        return {"sub": "firebase-user"}

    monkeypatch.setattr(main, "verify_firebase_token", verify)
    user = asyncio.run(main.require_firebase_user("Bearer test-token"))

    assert user["sub"] == "firebase-user"
    assert seen == {
        "token": "test-token",
        "audience": main.FIREBASE_PROJECT_ID,
    }


def test_chat_reports_missing_server_groq_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(
        main,
        "verify_firebase_token",
        lambda token, request, audience: {"sub": "firebase-user"},
    )
    request = ChatRequest(messages=[ChatMessage(role="user", content="Bonjour")])
    response = TestClient(main.app).post(
        "/chat",
        json={"messages": [message.model_dump() for message in request.messages]},
        headers={"Authorization": "Bearer test-token"},
    )

    assert response.status_code == 503


def test_chat_proxies_messages_with_server_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "server-only-test-key")
    monkeypatch.setattr(
        main,
        "verify_firebase_token",
        lambda token, request, audience: {"sub": "firebase-user"},
    )
    captured = {}

    class FakeResponse:
        status_code = 200
        is_error = False

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "Bonjour !"}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, headers, json):
            captured.update(url=url, headers=headers, payload=json)
            return FakeResponse()

    monkeypatch.setattr(main.httpx, "AsyncClient", FakeAsyncClient)
    response = TestClient(main.app).post(
        "/chat",
        json={"messages": [{"role": "user", "content": "Bonjour"}]},
        headers={"Authorization": "Bearer test-token"},
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "Bonjour !"
    assert captured["headers"]["Authorization"] == "Bearer server-only-test-key"
    assert captured["payload"]["messages"][0]["role"] == "system"
    assert captured["payload"]["messages"][1] == {
        "role": "user",
        "content": "Bonjour",
    }
    assert "server-only-test-key" not in captured["payload"]["messages"][1]["content"]
