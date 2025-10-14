# planner/llm.py
import os
import json
import requests
from typing import List, Dict, Any

def _heuristic_itinerary(dates: List[str],
                         candidate_places: List[Dict[str, Any]],
                         currency: str) -> Dict[str, Any]:
    """Fast, offline fallback if Ollama isn’t running or returns bad JSON."""
    days = {}
    per_day = max(3, min(6, max(1, len(candidate_places)//max(1,len(dates)))))
    idx = 0
    for d in dates:
        picks = []
        for _ in range(per_day):
            if idx >= len(candidate_places):
                break
            p = candidate_places[idx]
            idx += 1
            picks.append({
                "name": p.get("name"),
                "category": p.get("category","activity"),
                "lat": p.get("lat"),
                "lng": p.get("lng"),
                "est_cost": p.get("est_cost", 0),
                "notes": "Heuristic pick (clustered to cut transit)."
            })
        days[d] = picks
    return {"days": days}

def _ollama_chat(system: str, user: str, model: str, base: str, timeout: int = 40) -> str:
    """Call the local Ollama server. Requires `ollama pull <model>`."""
    url = f"{base.rstrip('/')}/api/chat"
    payload = {
        "model": model,
        "messages": [
            {"role":"system", "content": system},
            {"role":"user", "content": user}
        ],
        "stream": False,
        "options": {"temperature": 0.3}
    }
    r = requests.post(url, json=payload, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    return data.get("message", {}).get("content", "")

def generate_itinerary(city: str,
                       country: str,
                       dates: List[str],
                       interests: List[str],
                       pace: str,
                       food_pref: str,
                       transport_pref: str,
                       currency: str,
                       daily_budget: float,
                       candidate_places: List[Dict[str, Any]],
                       tips: str,
                       use_ollama: bool = False,
                       ollama_model: str = "llama3.2:3b") -> Dict[str, Any]:
    """Use Ollama if enabled; otherwise fall back to heuristic (free)."""
    if not use_ollama:
        return _heuristic_itinerary(dates, candidate_places, currency)

    base = os.getenv("OLLAMA_BASE", "http://localhost:11434")
    timeout = int(os.getenv("OLLAMA_TIMEOUT", "40"))

    days_str = "\n".join([f"- {d}" for d in dates])
    places_str = "\n".join([
        f"- {p.get('name')} ({p.get('category','activity')}) ~ {p.get('est_cost',0)} {currency} @ ({p.get('lat')},{p.get('lng')})"
        for p in candidate_places
    ][:80])

    system = "You are a travel planner specialized in low-cost student trips. Respond ONLY with JSON."
    user = f"""
Destination: {city}, {country}
Dates:
{days_str}

Traveler preferences:
- Interests: {", ".join(interests) or "none"}
- Pace: {pace}
- Food: {food_pref}
- Transport: {transport_pref}
- Target daily budget: {daily_budget} {currency}

Candidate places (with rough costs & coords):
{places_str}

Student tips:
{tips}

Rules:
- Propose 3-6 activities per day.
- Prefer clusters to reduce transit time.
- Respect daily budget; each item has 'est_cost' in {currency}.
- Include short 'notes' (when to go, savings tricks).
- Output JSON: {{"days": {{"YYYY-MM-DD": [{{"name": "...", "category": "...", "lat": 0, "lng": 0, "est_cost": 0, "notes": "..."}}]}}}}
"""
    try:
        content = _ollama_chat(system, user, model=ollama_model, base=base, timeout=timeout).strip()
        parsed = json.loads(content)
        if "days" not in parsed:
            parsed = {"days": parsed}
        return parsed
    except Exception:
        # Any connection/JSON error → reliable no-LLM fallback
        return _heuristic_itinerary(dates, candidate_places, currency)
