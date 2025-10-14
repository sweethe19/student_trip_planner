import folium
from typing import List, Dict, Any

def render_map(optimized_days: List[Dict[str, Any]]) -> str:
    lat, lng = 35.6764, 139.6993  # default Tokyo center
    for day in optimized_days:
        for a in day["activities"]:
            if a.get("lat") and a.get("lng"):
                lat, lng = a["lat"], a["lng"]
                break
        else:
            continue
        break

    m = folium.Map(location=[lat, lng], zoom_start=12)
    colors = ["blue","green","red","purple","orange","darkred","lightred","beige","darkblue","darkgreen"]

    for i, day in enumerate(optimized_days):
        color = colors[i % len(colors)]
        for a in day["activities"]:
            if a.get("lat") and a.get("lng"):
                folium.Marker(
                    location=[a["lat"], a["lng"]],
                    tooltip=a.get("name","Activity"),
                    popup=f"{a.get('name')} • {a.get('category','activity')} • ~{a.get('est_cost',0)}",
                    icon=folium.Icon(color=color, icon="info-sign")
                ).add_to(m)

    return m._repr_html_()
