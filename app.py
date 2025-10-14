import os
import io
import csv
import json
import math
import base64
import textwrap
import datetime as dt
from typing import List, Dict, Any, Tuple, Optional

import requests
import streamlit as st
from dotenv import load_dotenv

# Data layer: OpenTripMap-backed (worldwide, tourist-first)
from planner.data_sources import fetch_city_info, fetch_places_osm
from planner.map_utils import render_map  # your existing leaflet/JS helper (unchanged)

# =========================
# Constants & Settings
# =========================
MAINSTREAM_CURRENCIES = [
    "USD","EUR","GBP","SGD","AUD","CAD","JPY","INR","CNY","KRW",
    "HKD","TWD","MYR","THB","IDR","PHP","VND"
]
CURRENCY_SYMBOL = {
    "USD":"$", "EUR":"€", "GBP":"£", "SGD":"S$", "AUD":"A$", "CAD":"C$",
    "JPY":"¥", "INR":"₹", "CNY":"¥", "KRW":"₩", "HKD":"HK$", "TWD":"NT$",
    "MYR":"RM", "THB":"฿", "IDR":"Rp", "PHP":"₱", "VND":"₫"
}

INDOOR_CATEGORIES = {
    "museum","gallery","castle","monument","place_of_worship","cathedral","temple",
    "landmark","historic","attraction","arts_centre","theme_park"  # many are mixed; this is a hint
}
OUTDOOR_CATEGORIES = {
    "park","nature_reserve","viewpoint","tower","zoo"
}

OSRM_URL = "https://router.project-osrm.org/route/v1/foot"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
WIKI_API = "https://en.wikipedia.org/w/api.php"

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

def is_attraction(p: Dict[str, Any]) -> bool:
    cat = (p.get("category") or "").lower()
    return cat in {
        "attraction","museum","gallery","viewpoint","zoo","theme_park","arts_centre",
        "park","nature_reserve","place_of_worship","cathedral","temple","historic",
        "castle","monument","memorial","ruins","tower","landmark","tourism"
    }

def human_fee(p: Dict[str, Any], currency: str) -> str:
    fee_tag = p.get("fee")
    sym = CURRENCY_SYMBOL.get(currency, currency)
    if fee_tag:
        s = str(fee_tag).strip().lower()
        if s in ("no","free","0"):
            return "Free"
        try:
            return f"{float(s):g} {sym}"
        except Exception:
            return s
    est = p.get("est_cost", 0)
    return "Free" if est == 0 else f"~{est:g} {sym}"

# =========================
# Caching wrappers
# =========================
@st.cache_data(ttl=86400, show_spinner=False)
def cached_osrm_minutes(a: Tuple[float,float], b: Tuple[float,float]) -> Optional[int]:
    try:
        # OSRM expects lon,lat
        url = f"{OSRM_URL}/{a[1]},{a[0]};{b[1]},{b[0]}?overview=false&annotations=duration"
        r = requests.get(url, timeout=12)
        r.raise_for_status()
        data = r.json()
        secs = data["routes"][0]["duration"]
        return int(round(secs / 60.0))
    except Exception:
        return None

@st.cache_data(ttl=43200, show_spinner=False)
def cached_open_meteo_precip(lat: float, lon: float, dates: List[dt.date]) -> Dict[str, int]:
    # returns daily max precipitation probability (%) keyed by date iso
    try:
        start = min(dates).isoformat()
        end = (max(dates) + dt.timedelta(days=1)).isoformat()
        params = {
            "latitude": lat,
            "longitude": lon,
            "hourly": "precipitation_probability",
            "start_date": start,
            "end_date": end,
            "timezone": "auto",
        }
        r = requests.get(OPEN_METEO_URL, params=params, timeout=10)
        r.raise_for_status()
        j = r.json()
        times = j.get("hourly", {}).get("time", [])
        probs = j.get("hourly", {}).get("precipitation_probability", [])
        out: Dict[str, int] = {}
        for t, p in zip(times, probs):
            d = t.split("T")[0]
            out[d] = max(out.get(d, 0), int(p))
        return out
    except Exception:
        return {}

@st.cache_data(ttl=604800, show_spinner=False)
def cached_wiki_blurb_and_thumb(name: str, city: str) -> Tuple[str, Optional[str], Optional[str]]:
    """
    Return (blurb, thumbnail_url, page_url). All optional if not found.
    """
    try:
        # 1) Search
        q = f"{name} {city}"
        params = {
            "action": "query",
            "list": "search",
            "srsearch": q,
            "format": "json",
            "srlimit": 1,
            "utf8": 1
        }
        r = requests.get(WIKI_API, params=params, timeout=10)
        r.raise_for_status()
        res = r.json().get("query", {}).get("search", [])
        if not res:  # try name only
            params["srsearch"] = name
            r = requests.get(WIKI_API, params=params, timeout=10)
            r.raise_for_status()
            res = r.json().get("query", {}).get("search", [])
            if not res:
                return ("", None, None)

        page_title = res[0]["title"]

        # 2) Get extract + pageimage
        params = {
            "action": "query",
            "prop": "pageimages|extracts",
            "exintro": 1,
            "explaintext": 1,
            "titles": page_title,
            "pithumbsize": 360,
            "format": "json",
            "redirects": 1
        }
        r = requests.get(WIKI_API, params=params, timeout=10)
        r.raise_for_status()
        pages = r.json()["query"]["pages"]
        page = next(iter(pages.values()))
        blurb = (page.get("extract") or "").strip()
        thumb = (page.get("thumbnail") or {}).get("source")
        page_url = f"https://en.wikipedia.org/wiki/{page_title.replace(' ', '_')}"
        # Trim blurb to ~40 words
        words = blurb.split()
        blurb = " ".join(words[:40]) + ("…" if len(words) > 40 else "")
        return (blurb, thumb, page_url)
    except Exception:
        return ("", None, None)

# =========================
# Clustering & sequencing
# =========================
def kmeans_labels(coords: List[Tuple[float,float]], k: int) -> Optional[List[int]]:
    try:
        import numpy as np
        from sklearn.cluster import KMeans
        X = np.array(coords)
        k = max(1, min(k, len(coords)))
        model = KMeans(n_clusters=k, n_init="auto", random_state=0)
        return list(model.fit_predict(X))
    except Exception:
        return None

def greedy_groups(coords: List[Tuple[float,float]], k: int) -> List[int]:
    # Fallback: split by angle around center
    if not coords:
        return []
    latc = sum(c[0] for c in coords) / len(coords)
    lonc = sum(c[1] for c in coords) / len(coords)
    def angle(c):
        return math.atan2(c[0]-latc, c[1]-lonc)
    sorted_idx = sorted(range(len(coords)), key=lambda i: angle(coords[i]))
    groups = [0]*len(coords)
    chunk = max(1, math.ceil(len(coords)/k))
    g=0
    for idx, i in enumerate(sorted_idx):
        groups[i] = g
        if (idx+1) % chunk == 0 and g < k-1:
            g += 1
    return groups

def nearest_neighbor_order(points: List[Dict[str, Any]], start: Tuple[float,float]) -> List[Dict[str, Any]]:
    # simple greedy TSP starting near city center
    if not points: return []
    rem = points[:]
    cur = min(rem, key=lambda p: haversine_km(start[0], start[1], p["lat"], p["lng"]))
    order = [cur]; rem.remove(cur)
    while rem:
        nxt = min(rem, key=lambda p: haversine_km(cur["lat"], cur["lng"], p["lat"], p["lng"]))
        order.append(nxt); rem.remove(nxt); cur = nxt
    return order

def bias_by_weather(items: List[Dict[str, Any]], indoor_bias: bool) -> List[Dict[str, Any]]:
    # Nudge indoor items up if indoor_bias=True (rainy)
    if not indoor_bias: return items
    def score(p):
        cat = (p.get("category") or "").lower()
        return (1 if cat in INDOOR_CATEGORIES else 0, -int(p.get("_rate",0)))
    return sorted(items, key=score, reverse=True)

# =========================
# Export helpers (CSV, ICS, PDF)
# =========================
def export_csv(itinerary: Dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Day","Name","Category","Lat","Lng","Fee","InfoURL"])
    for day in itinerary["days"]:
        d = day["date"]
        for a in day["attractions"]:
            w.writerow([d, a.get("name",""), a.get("category",""), a.get("lat",""), a.get("lng",""),
                        a.get("_fee_human",""), a.get("_wiki_url","") or ""])
    return buf.getvalue().encode("utf-8")

def export_ics(itinerary: Dict[str, Any], city: str, tz: str = "UTC") -> str:
    # Simple 3 time blocks per day: 09:00, 13:00, 17:00
    def vevent(dtstart_iso, title, lat, lng, url):
        return (
            "BEGIN:VEVENT\n"
            f"DTSTART:{dtstart_iso}\n"
            f"SUMMARY:{title}\n"
            f"LOCATION:{lat},{lng}\n"
            f"URL:{url or ''}\n"
            "END:VEVENT\n"
        )
    ics = "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//StudentTripPlanner//EN\n"
    for day in itinerary["days"]:
        date = day["date"]  # YYYY-MM-DD
        times = ["090000","130000","170000"]
        for i, a in enumerate(day["attractions"][:3]):  # first 3 get time blocks
            dtstart_iso = date.replace("-","") + "T" + times[i] + "Z"
            ics += vevent(dtstart_iso, a.get("name","Attraction"), a.get("lat",""), a.get("lng",""), a.get("_wiki_url"))
    ics += "END:VCALENDAR\n"
    return ics

def _content_width(pdf) -> float:
    return pdf.w - pdf.l_margin - pdf.r_margin

def _newline(pdf, h: float = 2.0):
    pdf.ln(h); pdf.set_x(pdf.l_margin)

def _ascii_fallback(s: str) -> str:
    return s.encode("latin-1", "ignore").decode("latin-1")

def _wrap_for_pdf(s: str, width: int = 95, unicode_ok: bool = True) -> str:
    s = (s.replace("—","-").replace("–","-").replace("•","-").replace("·","-")
           .replace("“",'"').replace("”",'"').replace("’","'").replace("\u200b",""))
    if not unicode_ok:
        s = _ascii_fallback(s)
    tokens = s.split(" ")
    fixed = []
    for t in tokens:
        if len(t) > width:
            fixed.append("\n".join(textwrap.wrap(t, width=width, break_long_words=True, break_on_hyphens=True)))
        else:
            fixed.append(t)
    s2 = " ".join(fixed)
    return textwrap.fill(s2, width=width, break_long_words=True, break_on_hyphens=True)

def export_pdf(itinerary: Dict[str, Any], city: str, country: str, currency: str) -> bytes:
    try:
        from fpdf import FPDF
    except ImportError:
        st.error("PDF export requires `fpdf2`. Install:  pip install fpdf2")
        return b""

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.set_margins(12, 12, 12)
    pdf.add_page()

    # Try load a Unicode TTF (drop DejaVuSans.ttf into ./fonts for best results)
    unicode_ok = False
    FONT_CANDIDATES = [
        os.path.join("fonts", "DejaVuSans.ttf"),
        os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf"),
        r"C:\Windows\Fonts\arialuni.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    for fp in FONT_CANDIDATES:
        if os.path.exists(fp):
            try:
                pdf.add_font("UNI", "", fp, uni=True)
                pdf.add_font("UNI", "B", fp, uni=True)
                unicode_ok = True
                break
            except Exception:
                pass
    font = "UNI" if unicode_ok else "Helvetica"

    cw = _content_width(pdf)
    pdf.set_font(font, "B" if unicode_ok else "", 16)
    pdf.set_x(pdf.l_margin)
    title = f"Itinerary — {city}{', ' + country if country else ''}"
    pdf.multi_cell(cw, 8, _wrap_for_pdf(title, width=90, unicode_ok=unicode_ok))
    _newline(pdf, 2)

    pdf.set_font(font, size=11)
    for day in itinerary["days"]:
        pdf.set_font(font, "B" if unicode_ok else "", 13); pdf.set_x(pdf.l_margin)
        pdf.cell(cw, 7, _wrap_for_pdf(day["date"], unicode_ok=unicode_ok), ln=True)

        pdf.set_font(font, "B" if unicode_ok else "", 12); pdf.set_x(pdf.l_margin)
        pdf.cell(cw, 6, _wrap_for_pdf("Attractions (tourist-first)", unicode_ok=unicode_ok), ln=True)

        pdf.set_font(font, size=11)
        if day["attractions"]:
            for a in day["attractions"]:
                nm = a.get("name","Attraction")
                cat = (a.get("category","attraction")).replace("_"," ").title()
                fee = a.get("_fee_human","-")
                tmin = a.get("_walk_min")
                extra = f" | walk: {tmin} min" if tmin else ""
                line = f"- {nm}  |  {cat}  |  fee: {fee}{extra}"
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(cw, 6, _wrap_for_pdf(line, width=95, unicode_ok=unicode_ok))
        else:
            pdf.set_x(pdf.l_margin); pdf.cell(cw, 6, _wrap_for_pdf("-", unicode_ok=unicode_ok), ln=True)
        _newline(pdf, 3)

    pdf.set_font(font, "I" if unicode_ok else "", 9); pdf.set_x(pdf.l_margin)
    note = "POIs: OpenTripMap • Blurps/Images: Wikipedia • Walk times: OSRM • Weather: Open-Meteo"
    pdf.multi_cell(cw, 5, _wrap_for_pdf(note, width=100, unicode_ok=unicode_ok))

    out = pdf.output(dest="S")
    if isinstance(out, (bytes, bytearray)): return bytes(out)
    return out.encode("latin1", "replace")

# =========================
# UI — Styling
# =========================
GLOBAL_CSS = """
<style>
section.main > div { padding-top: 0rem; }
.block-container { padding-top: 1rem; padding-bottom: 3rem; }

/* Header */
.app-hero {
  background: linear-gradient(135deg, #0ea5e9 0%, #22c55e 100%);
  color: #ffffff;
  padding: 18px 20px;
  border-radius: 16px;
  margin-bottom: 14px;
  box-shadow: 0 10px 30px rgba(0,0,0,0.08);
}
.app-hero h1 { margin: 0 0 6px 0; font-size: 1.6rem; line-height: 1.2; }
.app-hero p { margin: 0; opacity: 0.95; }

/* Cards */
.card {
  border: 1px solid rgba(0,0,0,0.06);
  border-radius: 14px;
  padding: 14px 14px 12px 14px;
  margin: 8px 0;
  background: #ffffff;
  box-shadow: 0 6px 20px rgba(0,0,0,0.05);
}
.card h4 { margin: 0 0 6px 0; font-size: 1.04rem; }
.meta { display:flex; gap:8px; flex-wrap: wrap; margin-top: 6px; }
.badge { display:inline-block; padding: 2px 8px; border-radius: 999px;
  background: #f1f5f9; font-size: 0.78rem; color:#0f172a; border:1px solid #e2e8f0; }
.badge.primary { background: #e0f2fe; border-color:#bae6fd; color:#075985; }
.badge.success { background: #dcfce7; border-color:#bbf7d0; color:#14532d; }
.badge.warn { background: #fff7ed; border-color:#fed7aa; color:#7c2d12; }

/* Images */
.thumb { width: 100%; border-radius: 10px; margin: 6px 0; }

/* Section headings */
.section-title { margin-top: 12px; margin-bottom: 6px; font-weight: 600; }

/* Download row */
.dl-row { display:flex; gap:10px; flex-wrap:wrap; }
</style>
"""

# =========================
# Query state (shareable links)
# =========================
def state_to_url(state: dict) -> str:
    raw = json.dumps(state, separators=(",",":")).encode("utf-8")
    b = base64.urlsafe_b64encode(raw).decode("ascii")
    # st.query_params is available in recent Streamlit; build local relative link:
    return f"?state={b}"

def url_to_state() -> dict:
    try:
        qp = st.query_params  # Streamlit >= 1.30
        s = qp.get("state", None)
        if not s:
            return {}
        raw = base64.urlsafe_b64decode(s.encode("ascii"))
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}

# =========================
# Main
# =========================
def main():
    load_dotenv()
    st.set_page_config(page_title="Student Trip Planner", page_icon="🧭", layout="wide")
    st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

    # Hero
    st.markdown(
        """
        <div class="app-hero">
          <h1>🧭 Student Trip Planner</h1>
          <p>Tourist-first itineraries worldwide. Clusters by area • Weather-aware • Route times • Share & export.</p>
        </div>
        """,
        unsafe_allow_html=True
    )

    # Load optional state from URL
    init = url_to_state()
    def _gi(name, default):
        return init.get(name, default)

    # ===== Sidebar =====
    with st.sidebar:
        st.header("Plan settings")

        c1, c2 = st.columns(2)
        with c1:
            city = st.text_input("City", value=_gi("city","Singapore"))
        with c2:
            country = st.text_input("Country", value=_gi("country","Singapore"))

        today = dt.date.today()
        d1, d2 = st.columns(2)
        with d1:
            start_date = st.date_input("Start", value=dt.date.fromisoformat(_gi("start", (today + dt.timedelta(days=7)).isoformat())))
        with d2:
            end_date = st.date_input("End", value=dt.date.fromisoformat(_gi("end", (today + dt.timedelta(days=9)).isoformat())))
        if end_date < start_date:
            st.warning("End date must be after start date.")

        c3, c4 = st.columns(2)
        with c3:
            currency = st.selectbox("Currency", MAINSTREAM_CURRENCIES, index=MAINSTREAM_CURRENCIES.index(_gi("currency","USD")))
        with c4:
            per_day = st.slider("Attractions per day", 3, 10, int(_gi("per_day", 6)))

        st.divider()
        st.caption("Search & ranking")
        radius_m   = st.slider("Radius around center (m)", 3000, 20000, int(_gi("radius_m", 7000)), 500)
        max_places = st.slider("Max attractions fetched", 40, 250, int(_gi("max_places", 160)), 10)
        min_rate   = st.select_slider("Min popularity (0–3)", options=[0,1,2,3], value=int(_gi("min_rate", 2)))
        max_walk_km = st.slider("Max distance from center (km)", 2, 30, int(_gi("max_walk_km", 12)))

        st.caption("Keyword boosts (comma-separated) — push specific must-sees up")
        boost_input = st.text_input("Examples: marina bay, merlion, sentosa", value=_gi("boosts",""))
        user_boosts = [b.strip() for b in boost_input.split(",") if b.strip()]

        # Generate + Share links
        colg1, colg2 = st.columns([2,1])
        with colg1:
            generate = st.button("✨ Generate itinerary", use_container_width=True)
        with colg2:
            if st.button("🔗 Copy share link", use_container_width=True):
                state = {
                    "city": city, "country": country, "start": start_date.isoformat(), "end": end_date.isoformat(),
                    "currency": currency, "per_day": per_day, "radius_m": radius_m, "max_places": max_places,
                    "min_rate": min_rate, "max_walk_km": max_walk_km, "boosts": boost_input
                }
                st.session_state["share_url"] = state_to_url(state)

        if "share_url" in st.session_state:
            st.caption("Share this link (opens your settings):")
            st.code(st.session_state["share_url"])

    if not generate:
        st.info("Set your city, dates, and filters on the left, then click **Generate itinerary**.")
        return
    if end_date < start_date:
        st.stop()

    # ===== Locate city =====
    with st.spinner("Locating city…"):
        info = fetch_city_info(f"{city}, {country}".strip(", "))
        if not info:
            st.error("Could not locate that city. Try adding the country or a different spelling.")
            st.stop()
        center = (info["lat"], info["lon"])
        bbox = info["bbox"]

    # ===== Weather (rain-aware days) =====
    days = [start_date + dt.timedelta(days=i) for i in range((end_date - start_date).days + 1)]
    rain = cached_open_meteo_precip(center[0], center[1], days)  # {yyyy-mm-dd: max%}
    indoor_days = {d.isoformat(): (rain.get(d.isoformat(), 0) >= 60) for d in days}

    # ===== Fetch attractions =====
    with st.spinner("Fetching tourist attractions…"):
        try:
            raw = fetch_places_osm(
                city_center=center,
                interests=[],
                radius_m=radius_m,
                max_places=max_places,
                city_bbox=bbox,
                mode="tourist",
            )
        except Exception as e:
            st.error(f"OpenTripMap request failed: {e}")
            st.stop()

    # Annotate with distance; filter
    atts = []
    for p in raw:
        if not is_attraction(p):
            continue
        p["_dist_km"] = round(haversine_km(center[0], center[1], p["lat"], p["lng"]), 2)
        if p["_dist_km"] <= max_walk_km and int(p.get("_rate",0)) >= min_rate:
            atts.append(p)

    # ===== Keyword boost, then cluster by day
    def keyword_bonus(name: str) -> float:
        n = (name or "").lower()
        return sum(1.5 for kw in user_boosts if kw and kw.lower() in n)

    def base_score(p):
        return 2.5*int(p.get("_rate",0)) + keyword_bonus(p.get("name","")) - 0.06*p["_dist_km"]

    atts.sort(key=base_score, reverse=True)

    coords = [(p["lat"], p["lng"]) for p in atts]
    labels = kmeans_labels(coords, len(days)) if len(coords) >= len(days) else None
    if not labels:
        labels = greedy_groups(coords, len(days))

    cluster_buckets: Dict[int, List[Dict[str,Any]]] = {}
    for p, lbl in zip(atts, labels):
        cluster_buckets.setdefault(lbl, []).append(p)

    # ===== Build ordered days (bias indoor if rainy) =====
    itinerary_days: List[Dict[str, Any]] = []
    for i, d in enumerate(days):
        group = cluster_buckets.get(i, [])
        # bias by weather
        group = bias_by_weather(group, indoor_days[d.isoformat()])
        # greedy route order within group
        ordered = nearest_neighbor_order(group, center)[:per_day]
        # add wiki blurbs & thumbnails (cached)
        for a in ordered:
            blurb, thumb, page_url = cached_wiki_blurb_and_thumb(a["name"], city)
            a["_blurb"] = blurb
            a["_thumb"] = thumb
            a["_wiki_url"] = page_url
            a["_fee_human"] = human_fee(a, currency)
        itinerary_days.append({"date": d.isoformat(), "attractions": ordered})

    # ===== Add walking times between consecutive stops (OSRM) =====
    for day in itinerary_days:
        acts = day["attractions"]
        for i in range(1, len(acts)):
            a = acts[i-1]; b = acts[i]
            mins = cached_osrm_minutes((a["lat"], a["lng"]), (b["lat"], b["lng"]))
            b["_walk_min"] = mins

    itinerary = {"city": city, "country": country, "currency": currency, "days": itinerary_days}

    # ===== Tabs
    plan_tab, map_tab, export_tab = st.tabs(["🗓️ Plan", "🗺️ Map", "⬇️ Export"])

    with plan_tab:
        st.subheader(f"{city}, {country}".strip(", "))
        # Weather strip
        wx_badges = []
        for d in days:
            iso = d.isoformat()
            prob = rain.get(iso, 0)
            label = f"{iso}: {'☔' if prob>=60 else '🌤️'} {prob}% rain"
            wx_badges.append(f"<span class='badge {'warn' if prob>=60 else 'success'}'>{label}</span>")
        st.markdown("<div class='meta'>" + " ".join(wx_badges) + "</div>", unsafe_allow_html=True)

        # Day cards
        for day in itinerary_days:
            st.markdown(f"### 📅 {day['date']} {'☔ Indoor bias' if indoor_days.get(day['date']) else ''}")
            st.markdown('<div class="section-title">Attractions</div>', unsafe_allow_html=True)
            if not day["attractions"]:
                st.info("No attractions found for this day — try widening radius or lowering Min popularity.")
                continue

            for idx, a in enumerate(day["attractions"], start=1):
                name = a.get("name","Attraction")
                cat = (a.get("category","attraction")).replace("_"," ").title()
                rate = int(a.get("_rate", 0))
                dist = a.get("_dist_km", 0)
                fee = a.get("_fee_human","-")
                mins = a.get("_walk_min")
                blurb = a.get("_blurb") or ""
                thumb = a.get("_thumb")
                wiki = a.get("_wiki_url") or ""

                # card layout
                colL, colR = st.columns([2,1])
                with colL:
                    st.markdown(
                        f"""
                        <div class="card">
                            <h4>#{idx} 🏛️ {name}</h4>
                            <div class="meta">
                                <span class="badge primary">{cat}</span>
                                <span class="badge">{'★'*rate + '☆'*(3-rate)} popularity</span>
                                <span class="badge">{dist:.1f} km from center</span>
                                <span class="badge success">{fee}</span>
                                {f"<span class='badge'>walk from prev: {mins} min</span>" if mins else ""}
                            </div>
                        """,
                        unsafe_allow_html=True
                    )
                    if blurb:
                        st.write(blurb + (f" [Wikipedia]({wiki})" if wiki else ""))
                    st.markdown("</div>", unsafe_allow_html=True)
                with colR:
                    if thumb:
                        st.markdown(f"<img class='thumb' src='{thumb}'/>", unsafe_allow_html=True)
                    else:
                        st.empty()

    with map_tab:
        st.subheader("Interactive map")
        try:
            mapped = [{"date": d["date"], "activities": d["attractions"]} for d in itinerary_days]
            st.components.v1.html(render_map(mapped), height=560, scrolling=True)
        except Exception as e:
            st.warning(f"Map render issue: {e}")

    with export_tab:
        st.subheader("Download your itinerary")
        st.caption("Share with friends, add to your calendar, or print it out.")

        # JSON
        st.download_button(
            "📦 Download JSON",
            data=json.dumps(itinerary, indent=2, ensure_ascii=False),
            file_name=f"{city.lower().replace(' ','-')}-itinerary.json",
            mime="application/json",
            use_container_width=True
        )

        # CSV
        st.download_button(
            "📄 Download CSV",
            data=export_csv(itinerary),
            file_name=f"{city.lower().replace(' ','-')}-itinerary.csv",
            mime="text/csv",
            use_container_width=True
        )

        # ICS
        ics = export_ics(itinerary, city)
        st.download_button(
            "📅 Add to Calendar (.ics)",
            data=ics.encode("utf-8"),
            file_name=f"{city.lower().replace(' ','-')}-itinerary.ics",
            mime="text/calendar",
            use_container_width=True
        )

        # PDF
        pdf_bytes = export_pdf(itinerary, city, country, currency)
        st.download_button(
            "🖨️ Download PDF",
            data=pdf_bytes,
            file_name=f"{city.lower().replace(' ','-')}-itinerary.pdf",
            mime="application/pdf",
            disabled=(pdf_bytes == b""),
            use_container_width=True
        )

    st.caption("Sources: OpenTripMap • OSRM • Open-Meteo • Wikipedia. Caching enabled for speed and reliability.")

# Entrypoint
if __name__ == "__main__":
    main()
