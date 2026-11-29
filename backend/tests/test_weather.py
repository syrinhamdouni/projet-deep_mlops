import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import main


@pytest.fixture
def authenticated_client():
    previous_overrides = main.app.dependency_overrides.copy()
    main.app.dependency_overrides[main.require_firebase_user] = lambda: {
        "uid": "test-user"
    }
    try:
        with TestClient(main.app) as client:
            yield client
    finally:
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(previous_overrides)


def install_weather_mock(monkeypatch, handler):
    real_async_client = main.httpx.AsyncClient

    def mock_async_client(*, timeout):
        transport = httpx.MockTransport(handler)
        return real_async_client(transport=transport, timeout=timeout)

    monkeypatch.setattr(main.httpx, "AsyncClient", mock_async_client)


def test_weather_requires_firebase_authentication():
    with TestClient(main.app) as client:
        response = client.get("/weather/current", params={"lat": 36.8, "lon": 10.1})

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("lat", "lon"),
    [
        (90.1, 10),
        (-90.1, 10),
        (36, 180.1),
        (36, -180.1),
        (float("nan"), 10),
        (36, float("inf")),
    ],
)
def test_weather_rejects_invalid_coordinates(authenticated_client, lat, lon):
    response = authenticated_client.get(
        "/weather/current",
        params={"lat": lat, "lon": lon},
    )

    assert response.status_code == 422


def test_weather_passes_through_provider_payload_and_uses_server_key(
    authenticated_client, monkeypatch
):
    monkeypatch.setenv("OPENWEATHER_API_KEY", "test-setting")
    expected_payload = {
        "main": {"temp": 21.4, "humidity": 61},
        "weather": [{"description": "partly cloudy"}],
        "wind": {"speed": 3.2},
        "name": "Tunis",
    }

    def handler(request):
        params = request.url.params
        assert request.url.host == "api.openweathermap.org"
        assert request.url.path == "/data/2.5/weather"
        assert params["lat"] == "36.8"
        assert params["lon"] == "10.1"
        assert params["appid"] == "test-setting"
        assert params["units"] == "metric"
        assert params["lang"] == "fr"
        return httpx.Response(200, json=expected_payload)

    install_weather_mock(monkeypatch, handler)
    response = authenticated_client.get(
        "/weather/current",
        params={"lat": 36.8, "lon": 10.1},
    )

    assert response.status_code == 200
    assert response.json() == expected_payload


def test_weather_returns_service_unavailable_without_server_key(
    authenticated_client, monkeypatch
):
    monkeypatch.delenv("OPENWEATHER_API_KEY", raising=False)

    response = authenticated_client.get(
        "/weather/current",
        params={"lat": 36.8, "lon": 10.1},
    )

    assert response.status_code == 503


def test_weather_provider_errors_do_not_log_server_key(
    authenticated_client, monkeypatch, caplog
):
    key = "test-setting"
    monkeypatch.setenv("OPENWEATHER_API_KEY", key)

    def handler(request):
        raise httpx.ConnectError("mock connection failure", request=request)

    install_weather_mock(monkeypatch, handler)
    caplog.set_level(logging.WARNING, logger=main.__name__)

    response = authenticated_client.get(
        "/weather/current",
        params={"lat": 36.8, "lon": 10.1},
    )

    assert response.status_code == 502
    assert key not in caplog.text
    assert "api.openweathermap.org" not in caplog.text
