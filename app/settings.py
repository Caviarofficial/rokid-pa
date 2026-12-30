"""Local settings. Secrets may stay in existing private files."""
import os
from pathlib import Path


def load_local():
    from dotenv import load_dotenv
    load_dotenv(Path(os.getenv("PA_ENV_FILE", ".env")), override=False)


def credential(name):
    value = os.getenv(name)
    if value:
        return value
    path = os.getenv(name + "_FILE")
    try:
        return Path(path).read_text().strip() if path else None
    except (OSError, UnicodeError):
        return None


def model_key():
    return credential("MODEL_API_KEY")


def model_request_options():
    if os.getenv("MODEL_ENABLE_THINKING") == "0":
        return {"enable_thinking": False}
    return {}


def query_mode(requested=None):
    profile = os.getenv("PA_PROFILE", "replay")
    if profile not in {"replay", "live"}:
        raise ValueError("PA_PROFILE must be replay or live")
    mode = requested if requested is not None else os.getenv("PA_QUERY_MODE", profile)
    if mode not in {"replay", "live"}:
        raise ValueError("query mode must be replay or live")
    return mode


def query_configuration(mode):
    if mode == "replay":
        return {name: "fixture" for name in ("search", "route", "weather")}
    model = bool(os.getenv("MODEL_BASE_URL") and os.getenv("MODEL_NAME") and model_key())
    weather = (bool(os.getenv("OPEN_METEO_FORECAST_URL") and os.getenv("OPEN_METEO_GEOCODING_URL"))
               if os.getenv("WEATHER_PROVIDER") == "open-meteo" else
               os.getenv("WEATHER_PROVIDER") != "tokenplan" and bool(credential("AMAP_API_KEY")))
    search_provider = os.getenv("SEARCH_PROVIDER")
    searxng = bool(os.getenv("SEARXNG_SEARCH_URL"))
    search = {"tokenplan": model or searxng, "dashscope": model or searxng, "searxng": searxng}.get(
        search_provider, bool(credential("SEARCH_API_KEY")))
    return {name: "configured" if configured else "unconfigured" for name, configured in {
        "search": search,
        "route": bool(credential("AMAP_API_KEY") or os.getenv("OSRM_BASE_URL") or os.getenv("OSRM_WALKING_BASE_URL")),
        "weather": weather,
    }.items()}
