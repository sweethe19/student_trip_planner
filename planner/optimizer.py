from typing import List, Dict, Any, Tuple

def pick_activities_within_budget(candidates: List[Dict[str, Any]], daily_budget: float) -> Tuple[List[Dict[str, Any]], float]:
    '''
    Greedy-ish selection by sorting lowest cost first (students!).
    Replace with knapsack solver if you want optimal selections.
    '''
    if daily_budget is None or daily_budget <= 0:
        return ([], 0.0)

    items = sorted(candidates, key=lambda x: float(x.get('est_cost', 0.0)))
    chosen = []
    spend = 0.0
    for it in items:
        cost = float(it.get('est_cost', 0.0))
        if spend + cost <= daily_budget or cost == 0:
            chosen.append(it)
            spend += cost
    return (chosen, round(spend, 2))
