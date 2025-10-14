import os
import math
import requests
from typing import List, Dict, Any, Tuple, Optional

# Try to load .env if python-dotenv is available (does nothing if missing)
try:
    from dotenv import load_dotenv, find_dotenv
    _env_path = find_dotenv(usecwd=True)
    if _env_path:
        load_dotenv(_env_path)
except Exception:
    pass

# =========================
# OpenTripMap configuration
# =========================
OTM_BASE = "https://api.opentripmap.com/0.1"
OTM_LANG = "en"  # English responses
HTTP_TIMEOUT = 12
UA = {"User-Agent": "StudentTravelPlanner/1.0 (contact: you@example.com)"}

def _get_otm_key() -> str:
    key = ""
    try:
        import streamlit as st
        if hasattr(st, "secrets") and "OPENTRIPMAP_API_KEY" in st.secrets:
            key = st.secrets["OPENTRIPMAP_API_KEY"]
    except Exception:
        pass
    if not key:
        key = os.getenv("OPENTRIPMAP_API_KEY", "")
    return (key or "").strip()

# Map OpenTripMap "kinds" -> app categories
KIND_TO_CATEGORY = {
    "cultural": "attraction",
    "tourist_facilities": "attraction",
    "historic": "historic",
    "museums": "museum",
    "theatres_and_entertainments": "attraction",
    "landmarks": "landmark",
    "architecture": "attraction",
    "monuments": "monument",
    "religion": "place_of_worship",
    "natural": "park",
    "parks": "park",
    "gardens_and_parks": "park",
    "urban_environment": "attraction",
    "view_points": "viewpoint",
    "amusements": "theme_park",
    "zoo": "zoo",

    # Food-ish (expanded)
    "foods": "restaurant",
    "catering": "restaurant",
    "fast_food": "fast_food",
    "cafes": "cafe",
    "bars": "restaurant",
    "pubs": "restaurant",
    "food_courts": "food_court",
}

# Broad “tourist” kinds + **broader food kinds**
TOURIST_KINDS = (
    "interesting_places,cultural,historic,museums,landmarks,architecture,monuments,"
    "religion,parks,gardens_and_parks,urban_environment,view_points,amusements,zoo"
)
FOOD_KINDS = "foods,catering,fast_food,cafes,bars,pubs,food_courts"

# =========================
# Utilities
# =========================
def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi/2.0)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dl/2.0)**2
    return 2.0 * R * math.asin(math.sqrt(a))

# =========================
# Geocoding via Nominatim
# =========================
def fetch_city_info(query: str) -> Optional[Dict[str, Any]]:
    url = "https://nominatim.openstreetmap.org/search"
    params = {"format": "json", "limit": 1, "q": query, "addressdetails": 1}
    r = requests.get(url, params=params, headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    arr = r.json()
    if not arr:
        return None
    it = arr[0]
    lat = float(it["lat"]); lon = float(it["lon"])
    bb = it.get("boundingbox") or []
    if len(bb) == 4:
        south = float(bb[0]); north = float(bb[1]); west = float(bb[2]); east = float(bb[3])
        bbox = (south, west, north, east)
    else:
        d = 0.1
        bbox = (lat - d, lon - d, lat + d, lon + d)
    address = it.get("address", {})
    return {
        "lat": lat,
        "lon": lon,
        "bbox": bbox,
        "country_code": (address.get("country_code") or "").lower(),
        "display_name": it.get("display_name") or query,
    }

def fetch_city_ll(query: str) -> Optional[Tuple[float, float]]:
    info = fetch_city_info(query)
    return (info["lat"], info["lon"]) if info else None

# =========================
# OpenTripMap helpers
# =========================
def _otm_get(path: str, params: dict) -> dict:
    key = _get_otm_key()
    if not key:
        raise RuntimeError(
            "Missing OPENTRIPMAP_API_KEY. "
            "Add it to either:\n"
            " - .env (OPENTRIPMAP_API_KEY=YOUR_KEY)\n"
            " - or .streamlit/secrets.toml ([general]\\nOPENTRIPMAP_API_KEY=\"YOUR_KEY\")"
        )
    params = dict(params or {})
    params["apikey"] = key
    url = f"{OTM_BASE}/{OTM_LANG}{path}"
    r = requests.get(url, params=params, headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()

def _map_item(item: dict) -> Dict[str, Any]:
    name = item.get("name") or ""
    kinds_str = (item.get("kinds") or "")
    kinds = kinds_str.split(",") if kinds_str else []
    lat = (item.get("point") or {}).get("lat")
    lon = (item.get("point") or {}).get("lon")
    rate = int(item.get("rate", 0))

    chosen = "attraction"
    for k in kinds:
        k = k.strip()
        if k in KIND_TO_CATEGORY:
            chosen = KIND_TO_CATEGORY[k]
            break

    est_cost = 0 if chosen in [
        "park","place_of_worship","viewpoint","attraction","museum","landmark","monument"
    ] else 5
    if chosen in ["restaurant","fast_food","cafe","food_court"]:
        est_cost = 8

    return {
        "name": name,
        "category": chosen,
        "lat": lat,
        "lng": lon,
        "est_cost": est_cost,
        "fee": None,
        "_rate": rate,      # 0..3
        "_kinds": kinds,    # keep for scoring
    }

def _fetch_radius_paginated(lat: float, lon: float, radius_m: int, kinds: str, want: int, *, use_rate: bool = True) -> List[Dict[str, Any]]:
    """
    Pagination + graceful fallbacks.
    use_rate=True (default) applies rate=2 filter (good for attractions),
    use_rate=False for food (we don't want to filter them out by low popularity).
    """
    out: List[Dict[str, Any]] = []
    page_size = min(50, max(1, want))
    offset = 0

    def _try(_use_rate: bool, use_kinds: str) -> List[Dict[str, Any]]:
        params = {
            "lat": lat, "lon": lon, "radius": radius_m,
            "limit": page_size, "offset": offset, "kinds": use_kinds, "format": "json",
        }
        if _use_rate:
            params["rate"] = 2  # popular places (good for attractions)
        try:
            data = _otm_get("/places/radius", params)
            return [_map_item(x) for x in data if x.get("name") and x.get("point")]
        except requests.HTTPError as e:
            if getattr(e.response, "status_code", None) == 400:
                if _use_rate:
                    return _try(False, use_kinds)  # retry without 'rate'
                if use_kinds != "interesting_places":
                    return _try(False, "interesting_places")  # narrow kinds
            raise

    while len(out) < want:
        batch = _try(use_rate, kinds)
        if not batch:
            break
        out.extend(batch)
        offset += page_size

    return out[:want]

# =========================
# Global tourist popularity score (seedless)
# =========================
_CATEGORY_BOOSTS = {
    "landmark": 3.0,
    "museum": 2.5,
    "castle": 2.5,
    "monument": 2.2,
    "theme_park": 2.0,
    "zoo": 1.8,
    "viewpoint": 1.5,
    "park": 1.2,
    "place_of_worship": 1.2,
    "historic": 1.0,
    "attraction": 1.0,
}
_KEYWORDS = [
    "universal studios","disney","castle","palace","cathedral","basilica","temple",
    "shrine","mosque","church","synagogue","zoo","aquarium","theme park","amusement park",
    "tower","skytree","sky tree","shard","bridge","square","plaza","old town","old quarter",
    "fort","citadel","bay","waterfront","harbour","harbor","market","bazaar","observatory",
    "park","garden","botanical","museum","art museum","art gallery","memorial","national",
    "kremlin","acropolis","colosseum","opera","theatre","theater","unesco",
]
def haversine_km_vect(center: Tuple[float,float], lat: float, lon: float) -> float:
    return haversine_km(center[0], center[1], lat, lon)

def _keyword_bonus(name: str) -> float:
    n = (name or "").lower()
    bonus = 0.0
    for kw in _KEYWORDS:
        if kw in n:
            bonus += 1.0
    return min(bonus, 3.0)

def _category_bonus(category: str, kinds: List[str]) -> float:
    c = (category or "").lower()
    base = _CATEGORY_BOOSTS.get(c, 0.0)
    low = {k.strip().lower() for k in kinds or []}
    if "landmarks" in low: base += 0.5
    if "museums" in low:   base += 0.4
    return base

def _tourist_score(p: Dict[str, Any], center: Tuple[float, float]) -> float:
    score = 2.5 * int(p.get("_rate", 0))  # OTM popularity
    score += _category_bonus(p.get("category"), p.get("_kinds"))
    score += _keyword_bonus(p.get("name"))
    dkm = haversine_km_vect(center, p["lat"], p["lng"])
    score -= 0.06 * dkm
    return score

# =========================
# Public API: fetch places (worldwide, seedless)
# =========================
def fetch_places_osm(
    city_center: Tuple[float, float],
    interests: list,
    radius_m: int = 5000,
    max_places: int = 120,
    city_bbox: Optional[Tuple[float, float, float, float]] = None,
    *,
    country_iso2: Optional[str] = None,
    city_area_id: Optional[int] = None,
    mode: str = "tourist",
    seed_names: Optional[List[str]] = None,  # ignored (seedless)
) -> List[Dict[str, Any]]:
    """
    OpenTripMap-backed, global & seedless.
    Attractions: popularity-weighted (rate=2 where possible).
    Food: fetched WITHOUT popularity gate to avoid filtering everything out.
    """
    lat, lon = city_center
    # Attractions: prefer popular
    attractions = _fetch_radius_paginated(lat, lon, radius_m, TOURIST_KINDS, max_places, use_rate=True)
    # Food: NO popularity filter; get a decent batch
    foods = _fetch_radius_paginated(lat, lon, radius_m, FOOD_KINDS, max(30, max_places // 2), use_rate=False)

    # Ranking (attractions only)
    attractions.sort(key=lambda p: _tourist_score(p, city_center), reverse=True)
    # Food: by distance, then rough popularity
    foods.sort(key=lambda p: (haversine_km_vect(city_center, p["lat"], p["lng"]), -int(p.get("_rate", 0))))

    # Merge & de-dup by name, keep order
    seen = set(); out: List[Dict[str, Any]] = []
    for lst in (attractions, foods):
        for p in lst:
            n = p["name"]
            if n in seen: continue
            seen.add(n); out.append(p)

    return out[:max_places + max(30, max_places // 2)]  # allow extra for food; caller can filter
