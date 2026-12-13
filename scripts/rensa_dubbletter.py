# Engångsskript: tar bort dubblerade intervall (samma start) ur prisfilerna.
# Kör i repots rot: python scripts/rensa_dubbletter.py
import glob, json

for path in sorted(glob.glob("*/*/*/*.json")):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if "prices" not in data:
        continue
    unique = {p["start"]: p for p in data["prices"]}
    if len(unique) != len(data["prices"]):
        data["prices"] = [unique[k] for k in sorted(unique)]
        data["count"] = len(data["prices"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print("rättade", path)
