import re
from typing import Generator, List
from pathlib import Path

def date_range(start, end) -> Generator:
    d = start
    while d <= end:
        yield d
        d = d.fromordinal(d.toordinal() + 1)

def parse_currency(s: str, default_currency: str = "SGD"):
    if not s:
        return (50.0, default_currency)
    m = re.findall(r"([\d\.]+)", s)
    amount = float(m[0]) if m else 50.0
    currency = default_currency.upper()
    cc = re.findall(r"[A-Za-z]{3}", s)
    if cc:
        currency = cc[-1].upper()
    return amount, currency

def inject_tips(city: str, interests: List[str]) -> str:
    tips = []
    base_dir = Path(__file__).parent / "knowledge"
    for name in ["budget_tips.md", f"{city.lower()}.md"]:
        p = base_dir / name
        if p.exists():
            tips.append(p.read_text(encoding="utf-8", errors="ignore"))
    if not tips:
        return "Prefer free sights, walkable clusters, convenience-store breakfasts, weekly/daily transit passes."
    return "\n\n".join(tips[:2])
