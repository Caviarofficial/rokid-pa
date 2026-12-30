from datetime import datetime, timedelta, timezone
import pytest
from app.adapters import providers
from app.settings import query_mode


def test_stale_result_is_not_renewed_or_exposed():
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    result = providers.with_validity({"mode": "live", "answer": "outdated private fixture",
        "queried_at": old.isoformat(), "source": "fixture://stale", "usage": {"total_tokens": 7}}, 300)
    assert result["error"] == "stale_query_result"
    assert "answer" not in result and "outdated private fixture" not in str(result)
    assert result["usage"]["total_tokens"] == 7


def test_provider_expiry_cannot_be_extended_and_invalid_time_is_rejected():
    now = datetime.now(timezone.utc)
    result = providers.with_validity({"queried_at": now.isoformat(), "valid_until": (now - timedelta(seconds=1)).isoformat()}, 300)
    assert result["error"] == "stale_query_result"
    assert providers.with_validity({"queried_at": "2026-01-01T12:00:00"}, 300)["error"] == "source_timestamp_invalid"


def test_explicit_query_mode_is_consistent_and_invalid_modes_fail(monkeypatch):
    monkeypatch.setenv("PA_PROFILE", "replay")
    monkeypatch.setenv("PA_QUERY_MODE", "live")
    assert query_mode() == "live"
    assert query_mode("replay") == "replay"
    monkeypatch.setenv("PA_QUERY_MODE", "typo")
    with pytest.raises(ValueError):
        query_mode()
    monkeypatch.setenv("PA_PROFILE", "typo")
    with pytest.raises(ValueError):
        query_mode("replay")


def test_health_uses_explicit_query_mode_and_reports_config_not_connectivity(monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.main import app
    monkeypatch.setenv("PA_PROFILE", "replay")
    monkeypatch.setenv("PA_QUERY_MODE", "live")
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("WEATHER_PROVIDER", "amap")
    for variable in ("SEARCH_API_KEY", "SEARCH_API_KEY_FILE", "AMAP_API_KEY", "AMAP_API_KEY_FILE",
                     "OSRM_BASE_URL", "OSRM_WALKING_BASE_URL"):
        monkeypatch.delenv(variable, raising=False)
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.json()["query_mode"] == "live"
        assert all(state == "unconfigured" for state in response.json()["query_configuration"].values())


def test_empty_search_result_is_explicit_in_live_mode(monkeypatch):
    import httpx
    original = httpx.Client
    monkeypatch.setenv("PA_PROFILE", "live")
    monkeypatch.delenv("PA_QUERY_MODE", raising=False)
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("SEARCH_API_KEY", "synthetic-test-key")
    def client(**kwargs):
        return original(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"results": []})))
    monkeypatch.setattr(providers.httpx, "Client", client)
    result = providers.search("合成查无结果")
    assert result["mode"] == "live" and result["error"] == "no_results" and result["results"] == []


def test_open_meteo_returns_dated_model_data_and_rejects_stale_snapshots(monkeypatch):
    import httpx
    original = httpx.Client
    snapshot = int(datetime.now(timezone.utc).timestamp())
    monkeypatch.setenv("WEATHER_PROVIDER", "open-meteo")
    monkeypatch.setenv("OPEN_METEO_GEOCODING_URL", "https://weather.example/geocoding")
    monkeypatch.setenv("OPEN_METEO_FORECAST_URL", "https://weather.example/forecast")

    def send(request):
        if request.url.path == "/geocoding":
            return httpx.Response(200, json={"results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]})
        assert request.url.params["timeformat"] == "unixtime"
        return httpx.Response(200, json={"current": {
            "time": snapshot, "temperature_2m": -3, "weather_code": 0}})

    monkeypatch.setattr(providers.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(send)))
    result = providers.weather("北京", "live")
    assert result["data_kind"] == "current_model_conditions"
    assert result["temperature_c"] == -3
    assert result["reported_at"] == datetime.fromtimestamp(snapshot, timezone.utc).isoformat()
    snapshot -= 46 * 60
    assert providers.weather("北京", "live") == {"error": "stale_weather_data"}


def test_open_meteo_uses_city_local_date_for_tomorrow_forecast(monkeypatch):
    import httpx
    from zoneinfo import ZoneInfo

    original = httpx.Client
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    monkeypatch.setenv("WEATHER_PROVIDER", "open-meteo")
    monkeypatch.setenv("OPEN_METEO_GEOCODING_URL", "https://weather.example/geocoding")
    monkeypatch.setenv("OPEN_METEO_FORECAST_URL", "https://weather.example/forecast")

    def send(request):
        if request.url.path == "/geocoding":
            return httpx.Response(200, json={"results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]})
        assert request.url.params["timezone"] == "auto"
        assert "daily" in request.url.params and "current" not in request.url.params
        return httpx.Response(200, json={"timezone": "Asia/Shanghai", "daily": {
            "time": [today.isoformat(), tomorrow], "temperature_2m_min": [1, -6], "temperature_2m_max": [5, 3],
            "weather_code": [0, 2], "precipitation_probability_max": [0, 20]}})

    monkeypatch.setattr(providers.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(send)))
    result = providers.weather("北京", "live", day="tomorrow")
    assert result["data_kind"] == "daily_forecast"
    assert result["date"] == tomorrow
    assert result["temperature_min_c"] == -6 and result["temperature_max_c"] == 3
    assert result["precipitation_probability_max"] == 20


def test_search_does_not_return_a_model_answer_without_reported_source_urls(monkeypatch):
    import httpx
    original = httpx.Client
    monkeypatch.setenv("MODEL_API_KEY", "synthetic-key")
    monkeypatch.setenv("MODEL_BASE_URL", "https://model.example/v1")
    monkeypatch.setenv("MODEL_NAME", "synthetic-model")
    lookup = {"type": "web_search_call", "status": "completed", "action": {"sources": []}}
    response = {"usage": {"total_tokens": 20}, "output": [lookup, {"type": "message",
                "content": [{"type": "output_text", "text": "未经确认 https://fabricated.example/page"}]}]}

    def send(request):
        assert request.url.path.endswith("/responses")
        return httpx.Response(200, json=response)

    monkeypatch.setattr(providers.httpx, "Client", lambda **kwargs:
                        original(transport=httpx.MockTransport(send)))
    result = providers.tokenplan_search("合成问题")
    assert result["error"] == "search_sources_unavailable"
    assert "answer" not in result and result["usage"] == response["usage"]
    lookup["action"]["sources"] = [{"url": "https://source.example/page"}, {"url": "https://source.example/page"}]
    assert providers.tokenplan_search("合成问题")["results"] == [
        {"title": "source.example", "source": "https://source.example/page"}]


def test_search_results_keep_provider_urls_and_filter_invalid_entries(monkeypatch):
    import httpx
    monkeypatch.setenv("SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_SEARCH_URL", "https://search.example/search")

    def post(url, **kwargs):
        assert url == "https://search.example/search"
        assert kwargs["data"]["format"] == "json"
        return httpx.Response(200, request=httpx.Request("POST", url), json={"results": [
            {"title": "官方资料", "content": "示例", "url": "https://provider.example/help"},
            {"title": "duplicate", "url": "https://provider.example/help"},
            {"title": "invalid", "url": "javascript:alert(1)"}]})

    monkeypatch.setattr(providers.httpx, "post", post)
    result = providers.search("官方资料", "live")
    assert result["provider"] == "SearXNG"
    assert result["results"] == [{"title": "官方资料", "text": "示例", "source": "https://provider.example/help"}]


def test_transit_reports_missing_amap_even_with_an_osrm_service(monkeypatch):
    monkeypatch.delenv("AMAP_API_KEY", raising=False)
    monkeypatch.delenv("AMAP_API_KEY_FILE", raising=False)
    monkeypatch.setenv("OSRM_BASE_URL", "https://routing.example")
    result = providers.route("116.466485,39.995197", "116.46424,40.020642", "transit", "live",
                             city1="010", city2="010")
    assert result["error"] == "amap_not_configured"
    assert result["provider"] == "AMap"


def test_transit_requires_city_codes_and_preserves_alternatives(monkeypatch):
    import httpx
    monkeypatch.setenv("AMAP_API_KEY", "synthetic-route-key")
    assert providers.route("116.4,39.9", "116.41,39.91", "transit", "live") == {
        "error": "transit_citycodes_required"}

    def get(url, params, **kwargs):
        assert url.endswith("/v5/direction/transit/integrated")
        assert params["city1"] == params["city2"] == "010"
        assert params["AlternativeRoute"] == 2
        return httpx.Response(200, request=httpx.Request("GET", url), json={"status": "1", "route": {
            "transits": [{"cost": {"duration": "600"}, "distance": "1700"},
                         {"cost": {"duration": "840"}, "distance": "1400"}]}})

    monkeypatch.setattr(providers.httpx, "get", get)
    result = providers.route("116.4,39.9", "116.41,39.91", "transit", "live",
                             city1="010", city2="010", alternatives=2)
    assert result["minutes"] == 10
    assert result["alternatives"] == [{"minutes": 14.0, "distance_m": 1400}]
