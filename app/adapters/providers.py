"""Explicit provider configuration; live requests never fall back to fixtures."""
import os
import re
import unicodedata
from math import isfinite
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import httpx
from app.settings import credential, query_mode as resolve_query_mode


def _search(query, query_mode=None, scope="web"):
    if (query_mode or os.getenv("PA_PROFILE", "replay")) == "replay":
        return {"mode": "fixture", "source": "fixture://search", "query": query, "results": [
            {"title": "合成展览", "text": "2026-12-11 最晚18:30入场", "source": "fixture://exhibition"}]}
    if scope == "encyclopedia":
        return mediawiki_search(query)
    provider = os.getenv("SEARCH_PROVIDER")
    if provider == "searxng":
        return searxng_search(query)
    if provider in {"tokenplan", "dashscope"}:
        result = tokenplan_search(query)
        return searxng_search(query) if "error" in result and os.getenv("SEARXNG_SEARCH_URL") else result
    key = credential("SEARCH_API_KEY")
    if not key:
        return {"error": "search_not_configured", "results": []}
    with httpx.Client(timeout=15) as client:
        response = client.post(os.getenv("SEARCH_URL", "https://api.tavily.com/search"),
                               json={"query": query, "max_results": 3},
                               headers={"Authorization": "Bearer " + key})
        response.raise_for_status()
        data = response.json()
    rows = [{"title": row.get("title"), "text": row.get("content"), "source": row["url"]}
            for row in data.get("results", []) if isinstance(row, dict) and public_source(row.get("url"))]
    if not rows:
        return {"mode": "live", "provider": "Tavily-compatible search", "error": "no_results", "results": []}
    return {"mode": "live", "provider": "Tavily-compatible search", "results": rows}


def mediawiki_search(query):
    """Structured sources for encyclopedia lookups only."""
    from app.domain.store import timestamp
    endpoint = os.getenv("MEDIAWIKI_SEARCH_URL")
    if not endpoint:
        return {"error": "encyclopedia_not_configured", "results": []}
    base = urlsplit(endpoint)._replace(path="", query="", fragment="").geturl()
    try:
        response = httpx.get(endpoint, params={"q": query, "limit": 4}, timeout=8,
                             headers={"User-Agent": "RokidPA/0.1 (encyclopedia lookup)"})
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "encyclopedia_unavailable", "results": []}
    results = [
        {"title": row.get("title"), "text": row.get("description"),
         "source": base + "/wiki/" + quote(row["key"], safe="")}
        for row in data.get("pages", [])
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"]
    ]
    if not results:
        return {"error": "no_results", "results": []}
    return {"mode": "live", "provider": "Wikimedia", "scope": "encyclopedia",
            "source_note": "百科词条来源，不提供实时价格、营业时间或新闻状态。",
            "results": results, "queried_at": timestamp()}


def searxng_search(query):
    from app.domain.store import timestamp
    endpoint = os.getenv("SEARXNG_SEARCH_URL")
    if not endpoint:
        return {"error": "search_not_configured", "results": []}
    key = credential("SEARXNG_API_KEY")
    headers = {"Authorization": "Bearer " + key} if key else {}
    try:
        response = httpx.post(endpoint, data={"q": query, "format": "json", "language": "zh-CN"},
                              headers=headers, timeout=12)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "search_provider_unavailable", "results": []}
    results = []
    seen = set()
    for row in data.get("results", []) if isinstance(data, dict) else []:
        if not isinstance(row, dict) or not public_source(row.get("url")) or row["url"] in seen:
            continue
        seen.add(row["url"])
        results.append({"title": row.get("title"), "text": row.get("content"), "source": row["url"]})
        if len(results) >= 5:
            break
    if not results:
        return {"error": "no_results", "results": []}
    return {"mode": "live", "provider": "SearXNG", "results": results, "queried_at": timestamp()}


def public_source(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def named_poi(name, city=None):
    key = credential("AMAP_API_KEY")
    if not key:
        return {"error": "amap_not_configured"}
    params = {"key": key, "keywords": name, "page_size": 20}
    if city:
        params.update(region=city, city_limit="true")
    try:
        response = httpx.get("https://restapi.amap.com/v5/place/text", params=params, timeout=5)
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "amap_poi_unavailable"}
    if result.get("status") != "1":
        return {"error": "amap_poi_unavailable"}

    def normalize(value):
        value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())
        return value.removesuffix("(地铁站)") + "地铁站" if value.endswith("(地铁站)") else value

    matches = {}
    for poi in result.get("pois") or []:
        location = poi.get("location")
        if (not isinstance(location, str)
                or not re.fullmatch(r"-?\d{1,3}\.\d+,-?\d{1,3}\.\d+", location)):
            continue
        cityname = poi.get("cityname")
        if not isinstance(cityname, str):
            cityname = ""
        title = poi.get("name") or ""
        address = poi.get("address")
        labels = (title, cityname + title, cityname.removesuffix("市") + title,
                  address if isinstance(address, str) else "")
        if any(label and normalize(label) == normalize(name) for label in labels):
            matches[location] = {"location": location, "citycode": poi.get("citycode"),
                                 "label": cityname + title}
    if len(matches) == 1:
        return next(iter(matches.values()))
    return {"error": "ambiguous_poi" if matches else "unknown_poi"}


def _route(origin, destination, mode, query_mode=None, city1=None, city2=None, alternatives=1):
    from app.domain.store import timestamp
    if (query_mode or os.getenv("PA_PROFILE", "replay")) == "replay":
        return {"mode": "fixture", "origin": origin, "destination": destination,
                "transport": mode, "minutes": 35 if mode == "driving" else 60,
                "source": "fixture://route", "queried_at": timestamp()}
    if mode == "transit" and not (city1 and city2):
        return {"error": "transit_citycodes_required"}
    profile = os.getenv({"driving": "OSRM_BASE_URL", "walking": "OSRM_WALKING_BASE_URL"}.get(
        mode, "UNCONFIGURED_ROUTE_PROFILE"))
    key = credential("AMAP_API_KEY")
    if mode == "transit" and not key:
        return {"error": "amap_not_configured", "provider": "AMap",
                "source": "https://lbs.amap.com/api/webservice/guide/api/newroute"}
    if profile:
        result = osrm_route(origin, destination, mode, alternatives)
        if "error" not in result or not key:
            return result
    if not key:
        if os.getenv("OSRM_BASE_URL"):
            return {"error": "configured_osrm_profile_only_supports_driving"}
        return {"error": "amap_not_configured"}
    path = {"walking": "walking", "driving": "driving", "transit": "transit/integrated"}[mode]
    endpoint = "https://restapi.amap.com/v5/direction/" + path
    params = {"key": key, "origin": origin, "destination": destination, "show_fields": "cost"}
    if mode == "transit":
        params.update(city1=city1, city2=city2, AlternativeRoute=alternatives)
    elif mode == "walking":
        params["alternative_route"] = alternatives
    try:
        response = httpx.get(endpoint, params=params, timeout=12)
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "route_provider_unavailable"}
    if result.get("status") != "1":
        return {"error": "route_provider_rejected", "code": result.get("infocode")}
    routes = result.get("route", {}).get("transits" if mode == "transit" else "paths", [])
    summaries = []
    for row in routes[:alternatives]:
        try:
            seconds = int(row["cost"]["duration"])
            distance = int(row["distance"])
            if seconds < 0 or distance < 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        summary = {"minutes": round(seconds / 60, 1), "distance_m": distance}
        if mode == "transit":
            summary.update(transit_details(row))
        summaries.append(summary)
    if not summaries:
        return {"error": "no_route" if not routes else "route_data_invalid"}
    return {"mode": "live", "transport": mode, **summaries[0], "alternatives": summaries[1:],
            "source": "https://lbs.amap.com/api/webservice/guide/api/newroute", "provider": "AMap",
            "queried_at": timestamp()}


def transit_details(route):
    """Preserve provider-reported lines and stations for actionable transit answers."""
    legs = []
    for segment in route.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        transit = segment.get("bus")
        if not isinstance(transit, dict):
            continue
        lines = []
        for line in (transit.get("buslines") or transit.get("steps") or [])[:5]:
            if not isinstance(line, dict) or not isinstance(line.get("name"), str):
                continue
            departure = line.get("departure_stop")
            arrival = line.get("arrival_stop")
            lines.append({"line": line["name"],
                          "board": departure.get("name") if isinstance(departure, dict) else None,
                          "alight": arrival.get("name") if isinstance(arrival, dict) else None})
        if lines:
            legs.append({"line_options": lines})
    return {"transit_legs": legs[:12]} if legs else {}


def _weather(city, query_mode=None, *, day="current"):
    from app.domain.store import timestamp
    if (query_mode or os.getenv("PA_PROFILE", "replay")) == "replay":
        if day != "current":
            return {"mode": "fixture", "city": city, "data_kind": "daily_forecast", "day": day,
                    "temperature_min_c": 8, "temperature_max_c": 12, "weather": "雨",
                    "source": "fixture://weather", "queried_at": timestamp()}
        return {"mode": "fixture", "city": city, "weather": "雨", "temperature_c": 12,
                "source": "fixture://weather", "queried_at": timestamp()}
    if os.getenv("WEATHER_PROVIDER") == "open-meteo":
        return open_meteo_weather(city, day=day)
    if os.getenv("WEATHER_PROVIDER") == "tokenplan":
        return {"error": "weather_requires_structured_source"}
    key = credential("AMAP_API_KEY")
    if not key:
        return {"error": "amap_not_configured"}
    with httpx.Client(timeout=15) as client:
        result = client.get("https://restapi.amap.com/v3/weather/weatherInfo",
            params={"key": key, "city": city, "extensions": "base" if day == "current" else "all"}).json()
    if result.get("status") != "1":
        return {"error": "weather_provider_rejected", "code": result.get("infocode")}
    if day != "current":
        china = ZoneInfo("Asia/Shanghai")
        date = (datetime.now(china).date() + timedelta(days=day == "tomorrow")).isoformat()
        for forecast in result.get("forecasts", []):
            cast = next((row for row in forecast.get("casts", []) if row.get("date") == date), None)
            if not cast:
                continue
            try:
                reported = datetime.fromisoformat(forecast["reporttime"]).replace(tzinfo=china)
            except (KeyError, ValueError, TypeError):
                return {"error": "source_timestamp_invalid"}
            if not timedelta(minutes=-5) <= datetime.now(china) - reported < timedelta(days=1):
                return {"error": "stale_weather_data"}
            useful = {key: cast[key] for key in ("dayweather", "nightweather", "daytemp", "nighttemp", "daywind",
                                                   "nightwind", "daypower", "nightpower") if key in cast}
            if not useful:
                return {"error": "weather_data_invalid"}
            return {"mode": "live", "provider": "高德", "data_kind": "daily_forecast", "city": forecast.get("city", city),
                    "date": date, "forecast": useful, "reported_at": reported.isoformat(),
                    "source": "https://restapi.amap.com", "queried_at": timestamp()}
        return {"error": "no_weather_forecast_for_date"}
    observations = result.get("lives", [])
    if not observations:
        return {"error": "no_weather_data"}
    try:
        reported = min(datetime.fromisoformat(item["reporttime"]).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                       for item in observations)
    except (KeyError, ValueError, TypeError):
        return {"error": "source_timestamp_invalid"}
    if not recent_weather(reported):
        return {"error": "stale_weather_data"}
    return {"mode": "live", "observations": observations, "reported_at": reported.isoformat(),
            "source": "https://restapi.amap.com", "queried_at": timestamp()}


def recent_weather(reported):
    age = datetime.now(timezone.utc) - reported
    return timedelta(minutes=-5) <= age < timedelta(minutes=45)


def open_meteo_weather(city, *, day="current"):
    forecast_url = os.getenv("OPEN_METEO_FORECAST_URL")
    geocoding_url = os.getenv("OPEN_METEO_GEOCODING_URL")
    if not forecast_url or not geocoding_url:
        return {"error": "weather_not_configured"}
    key = credential("OPEN_METEO_API_KEY")
    credentials = {"apikey": key} if key else {}
    name, _, region = city.replace("，", ",").partition(",")
    name, region = name.strip(), region.strip().casefold().removesuffix("市")
    normalized = name.casefold().removesuffix("市")
    language = "zh" if any("\u3400" <= char <= "\u9fff" for char in name) else "en"
    params = {"name": normalized, "count": 10, "language": language, **credentials}
    with httpx.Client(timeout=12) as client:
        geocoding = client.get(geocoding_url, params=params)
        geocoding.raise_for_status()
        locations = [row for row in geocoding.json().get("results", [])
                     if row.get("name", "").strip().casefold().removesuffix("市") == normalized
                     and (not region or region in {str(row.get(field, "")).casefold().removesuffix("市")
                                                   for field in ("admin1", "country", "country_code")})]
        if len(locations) > 1:
            cities = [row for row in locations if row.get("feature_code") in {"PPLC", "PPLA", "PPLA2"}]
            if len(cities) == 1:
                locations = cities
        if len(locations) != 1:
            return {"error": "ambiguous_city" if locations else "city_not_found",
                    "candidates": [{k: row.get(k) for k in ("name", "admin1", "country")}
                                   for row in locations]}
        place = locations[0]
        fields = ({"current": "temperature_2m,weather_code", "timeformat": "unixtime", "timezone": "GMT"}
                   if day == "current" else {"daily": "weather_code,temperature_2m_min,temperature_2m_max,precipitation_probability_max",
                                             "forecast_days": 2, "timezone": "auto"})
        result = client.get(forecast_url, params={"latitude": place["latitude"], "longitude": place["longitude"],
                                                   **fields, **credentials})
        result.raise_for_status()
        data = result.json()
    if day != "current":
        return open_meteo_forecast(data, day, place["name"], forecast_url)
    current = data.get("current", {})
    try:
        reported = datetime.fromtimestamp(current["time"], timezone.utc)
        temperature = current["temperature_2m"]
        weather_code = current["weather_code"]
        if type(temperature) not in (int, float) or not isfinite(temperature) or type(weather_code) is not int:
            raise ValueError
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return {"error": "weather_data_invalid"}
    if not recent_weather(reported):
        return {"error": "stale_weather_data"}
    now = datetime.now(timezone.utc)
    source = urlsplit(forecast_url)._replace(query="", fragment="").geturl()
    return {"mode": "live", "provider": "Open-Meteo", "source": source,
            "city": place["name"], "data_kind": "current_model_conditions",
            "temperature_c": temperature, "wmo_weather_code": weather_code,
            "reported_at": reported.isoformat(), "queried_at": now.isoformat(),
            "valid_until": (reported + timedelta(minutes=45)).isoformat()}


def open_meteo_forecast(data, day, city, url):
    now = datetime.now(timezone.utc)
    try:
        zone = ZoneInfo(data["timezone"])
        date = (now.astimezone(zone).date() + timedelta(days=day == "tomorrow")).isoformat()
        daily = data["daily"]
        if date not in daily["time"]:
            return {"error": "no_weather_forecast_for_date"}
        index = daily["time"].index(date)
        low, high, code = (daily[key][index] for key in ("temperature_2m_min", "temperature_2m_max", "weather_code"))
        if any(type(value) not in (int, float) or not isfinite(value) for value in (low, high)) or type(code) is not int or low > high:
            raise ValueError
        probabilities = daily.get("precipitation_probability_max") or []
        rain = probabilities[index] if index < len(probabilities) else None
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, ZoneInfoNotFoundError):
        return {"error": "weather_data_invalid"}
    return {"mode": "live", "provider": "Open-Meteo", "data_kind": "daily_forecast", "city": city,
            "date": date, "timezone": zone.key, "temperature_min_c": low, "temperature_max_c": high,
            "wmo_weather_code": code, "precipitation_probability_max": rain,
            "source": urlsplit(url)._replace(query="", fragment="").geturl(), "queried_at": now.isoformat()}


def tokenplan_search(query):
    """Read URLs from Responses web-search metadata, never from generated prose."""
    from app.domain.store import timestamp
    from app.settings import model_key
    key = model_key()
    if not key or not os.getenv("MODEL_BASE_URL") or not os.getenv("MODEL_NAME"):
        return {"error": "search_not_configured", "results": []}
    try:
        with httpx.Client(timeout=45) as client:
            response = client.post(os.environ["MODEL_BASE_URL"].rstrip("/") + "/responses",
                headers={"Authorization": "Bearer " + key},
                json={"model": os.environ["MODEL_NAME"],
                      "input": "联网查询以下公开问题。优先使用直接相关的官方资料，简要回答。问题：" + query,
                      "tools": [{"type": "web_search"}],
                      "include": ["web_search_call.action.sources"], "max_output_tokens": 1400})
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "search_provider_unavailable", "results": []}
    output = data.get("output", [])
    usage = data.get("usage") or {}
    searches = [item for item in output if item.get("type") == "web_search_call"
                and item.get("status") == "completed"]
    if not searches:
        return {"error": "provider_did_not_confirm_retrieval", "results": [], "usage": usage}
    parts = [part for item in output if item.get("type") == "message"
             for part in item.get("content", []) if part.get("type") == "output_text"]
    annotations = [entry for part in parts for entry in part.get("annotations", [])
                   if entry.get("type") == "url_citation"]
    rows = annotations + [entry for item in searches for entry in (item.get("action") or {}).get("sources", [])]
    results = []
    seen = set()
    for row in rows:
        link = row.get("url")
        if not public_source(link) or link in seen:
            continue
        seen.add(link)
        results.append({"title": row.get("title") or urlsplit(link).hostname, "source": link})
        if len(results) == 5:
            break
    if not results:
        return {"error": "search_sources_unavailable", "results": [], "usage": usage}
    label = "DashScope/Qwen web search" if os.getenv("SEARCH_PROVIDER") == "dashscope" else "TokenPlan/Qwen web search"
    return {"mode": "live", "provider": label,
            "answer": "\n".join(part.get("text", "") for part in parts), "query": query, "queried_at": timestamp(),
            "results": results,
            "source_note": "链接来自服务商的检索记录，正文仍需结合原网页核对。",
            "search_requests": len(searches), "usage": usage}


def osrm_route(origin, destination, mode, alternatives=1):
    from app.domain.store import timestamp
    base = os.environ["OSRM_WALKING_BASE_URL" if mode == "walking" else "OSRM_BASE_URL"].rstrip("/")
    endpoint = base + "/route/v1/driving/" + origin + ";" + destination
    try:
        with httpx.Client(timeout=12, headers={"User-Agent": "RokidPA-Integration/1.0"}) as client:
            response = client.get(endpoint, params={"overview": "false",
                 "alternatives": alternatives - 1 if alternatives > 1 else "false"})
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "route_provider_unavailable"}
    if data.get("code") != "Ok" or not data.get("routes"):
        return {"error": "no_route"}
    rows = [{"minutes": round(row["duration"] / 60, 1), "distance_m": row["distance"]}
            for row in data["routes"][:alternatives]
            if isinstance(row.get("duration"), (int, float)) and isfinite(row["duration"])
            and isinstance(row.get("distance"), (int, float)) and isfinite(row["distance"])]
    if not rows:
        return {"error": "route_data_invalid"}
    return {"mode": "live", "transport": mode, **rows[0], "alternatives": rows[1:], "source": base,
            "queried_at": timestamp(), "traffic": "not_live_traffic",
            "attribution": "© OpenStreetMap contributors; routing by OSRM"}


def with_validity(result, seconds):
    from datetime import datetime, timedelta, timezone
    if "error" in result:
        return result
    current = datetime.now(timezone.utc)
    try:
        queried = datetime.fromisoformat(result["queried_at"]) if result.get("queried_at") else current
        expires = queried + timedelta(seconds=seconds)
        if result.get("valid_until"):
            expires = min(expires, datetime.fromisoformat(result["valid_until"]))
        if queried.tzinfo is None or expires.tzinfo is None:
            raise ValueError()
    except (ValueError, TypeError):
        return {"error": "source_timestamp_invalid", "usage": result.get("usage", {})}
    if expires <= current:
        return {"error": "stale_query_result", "source": result.get("source"),
                "queried_at": queried.isoformat(), "valid_until": expires.isoformat(),
                "usage": result.get("usage", {})}
    return {**result, "queried_at": queried.isoformat(),
            "valid_until": expires.isoformat(),
            "freshness_note": "TTL limits reuse of this query result; it does not verify freshness of source pages."}


def search(query, query_mode=None, *, scope="web"):
    return with_validity(_search(query, resolve_query_mode(query_mode), scope), 300)


def route(origin, destination, mode, query_mode=None, *, city1=None, city2=None, alternatives=1):
    return with_validity(_route(origin, destination, mode, resolve_query_mode(query_mode),
                                city1, city2, alternatives), 300)


def weather(city, query_mode=None, *, day="current"):
    return with_validity(_weather(city, resolve_query_mode(query_mode), day=day), 600)
