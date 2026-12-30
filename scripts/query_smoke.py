"""One low-volume public OSRM protocol probe plus the user's TokenPlan search."""
import json
import os
from pathlib import Path
from app.settings import load_local
load_local()
os.environ["PA_PROFILE"] = "live"
os.environ["SEARCH_PROVIDER"] = "tokenplan"
os.environ["WEATHER_PROVIDER"] = "tokenplan"
os.environ["OSRM_BASE_URL"] = "https://router.project-osrm.org"
from app.adapters.providers import search, route, weather

result = {"search": search("杭州地铁官方网站网址，给出来源链接。"),
          "route": route("120.1495,30.2423", "120.1642,30.2695", "driving"),
          "weather": weather("杭州")}
Path("reports/query-smoke.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
print(json.dumps({"search_mode": result["search"].get("mode"),
    "confirmed_search_requests": result["search"].get("search_requests"),
    "route_mode": result["route"].get("mode"), "route_minutes": result["route"].get("minutes"),
    "weather_search_requests": result["weather"].get("search_requests")}))
assert result["search"].get("search_requests", 0) > 0
assert result["route"].get("minutes", 0) > 0

assert result["weather"].get("search_requests",0) > 0
