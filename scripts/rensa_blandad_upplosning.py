# Engångsskript: rättar filer där två prisserier med olika upplösning blandats
# (DE och LU dec 2024 - sep 2025: SDAC-timpris + en extra 15-minutersserie).
# Samma regel som parse_entsoe_xml: före 15-minuters-SDAC (leveransdygn 2025-10-01)
# gäller timpriset, därefter 15-minuterspriset. En post med "fel" upplösning tas
# bara bort om en post med rätt upplösning täcker samma tid.
# Kör i repots rot: python scripts/rensa_blandad_upplosning.py
import glob, json, os, sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fetch_all_prices import preferred_step  # noqa: E402


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


for path in sorted(glob.glob("*/*/*/*.json")):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if "prices" not in data:
        continue
    items = [(ts(p["start"]), ts(p["end"]), p) for p in data["prices"]]
    if len({e - s for s, e, _ in items}) < 2:
        continue

    keep = []
    for s, e, p in items:
        want = preferred_step(s)
        if e - s != want and any(qe - qs == want and qs < e and s < qe for qs, qe, _ in items):
            continue
        keep.append(p)

    if len(keep) != len(data["prices"]):
        data["prices"] = keep
        data["count"] = len(keep)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print("rättade", path)
