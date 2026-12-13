import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# --- HISTORISK HÄMTNING (Valfritt) ---
# Lämna som None vid vanlig daglig körning via GitHub Actions.
# Fyll i datum (ÅÅÅÅ-MM-DD) om du vill backfilla historik manuellt.
CUSTOM_START_DATE = None  # Ex: "2024-12-01"
CUSTOM_END_DATE = None    # Ex: "2026-01-01"

# Konfiguration: Katalog/Område -> (Landskod, Lokal valuta, ENTSO-E EIC-kod)
ZONES = {
    # Sverige (SEK)
    "SE1": ("SE", "SEK", "10Y1001A1001A44P"),
    "SE2": ("SE", "SEK", "10Y1001A1001A45N"),
    "SE3": ("SE", "SEK", "10Y1001A1001A46L"),
    "SE4": ("SE", "SEK", "10Y1001A1001A47J"),
    # Danmark (DKK)
    "DK1": ("DK", "DKK", "10YDK-1--------W"),
    "DK2": ("DK", "DKK", "10YDK-2--------M"),
    # Norge (NOK)
    "NO1": ("NO", "NOK", "10YNO-1--------2"),
    "NO2": ("NO", "NOK", "10YNO-2--------T"),
    "NO3": ("NO", "NOK", "10YNO-3--------J"),
    "NO4": ("NO", "NOK", "10YNO-4--------9"),
    "NO5": ("NO", "NOK", "10Y1001A1001A48H"),
    # Finland & Baltikum (EUR)
    "FI":  ("FI", "EUR", "10YFI-1--------U"),
    "EE":  ("EE", "EUR", "10Y1001A1001A39I"),
    "LV":  ("LV", "EUR", "10YLV-1001A00074"),
    "LT":  ("LT", "EUR", "10YLT-1001A0008Q"),
    # Tyskland & Luxemburg (EUR)
    "DE":  ("DE", "EUR", "10Y1001A1001A82H"),
    "LU":  ("LU", "EUR", "10Y1001A1001A82H"),
    # Nederländerna (EUR)
    "NL":  ("NL", "EUR", "10YNL----------L"),
    # Storbritannien (GBP)
    ##"GB":  ("GB", "GBP", "10YGB----------A"),
    # Polen (PLN)
    "PL":  ("PL", "PLN", "10YPL-AREA-----S"),
    # Ukraina (UAH)
    ##"UA":  ("UA", "UAH", "10Y1001C00003F"),
    # Spanien & Portugal (EUR)
    "ES":  ("ES", "EUR", "10YES-REE------0"),
    "PT":  ("PT", "EUR", "10YPT-REN------W"),
}

FALLBACK_RATES_FROM_EUR = {
    "EUR": 1.0,
    "SEK": 11.40,
    "DKK": 7.46,
    "NOK": 11.75,
    "GBP": 0.84,
    "PLN": 4.30,
    "UAH": 44.50,
}


def get_eur_exchange_rates() -> dict[str, float]:
    """Hämtar aktuella växelkurser med EUR som basvaluta."""
    url = "https://open.er-api.com/v6/latest/EUR"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EnergyPriceFetcher/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("result") == "success" and "rates" in data:
                rates = FALLBACK_RATES_FROM_EUR.copy()
                for curr in rates.keys():
                    if curr in data["rates"]:
                        rates[curr] = float(data["rates"][curr])
                print(f"Hämtade aktuella växelkurser (EUR-bas): {rates}")
                return rates
    except Exception as e:
        print(f"Varning: Kunde inte hämta live-växelkurser ({e}), använder reservkurser.")
    return FALLBACK_RATES_FROM_EUR.copy()


def convert_currency(amount: float, from_curr: str, to_curr: str, eur_rates: dict[str, float]) -> float:
    """Konverterar belopp mellan två valutor via EUR."""
    if from_curr == to_curr:
        return amount
    if from_curr not in eur_rates or to_curr not in eur_rates:
        raise ValueError(f"Saknar växelkurs för konvertering {from_curr} -> {to_curr}")
    return (amount / eur_rates[from_curr]) * eur_rates[to_curr]


# Första leveransdygnet (1 okt 2025, CEST) med 15-minuterspriser i SDAC. Före det var
# day-ahead-priset timpris; ENTSO-E kan då även svara med en extra 15-minutersserie
# (t.ex. för DE-LU) som inte är SDAC-priset.
SDAC_15MIN_GO_LIVE = datetime(2025, 9, 30, 22, 0, tzinfo=timezone.utc)


def preferred_step(period_start: datetime) -> timedelta:
    return timedelta(minutes=15) if period_start >= SDAC_15MIN_GO_LIVE else timedelta(hours=1)


def parse_entsoe_xml(xml_data: str, target_currency: str, eur_rates: dict[str, float]) -> list[dict]:
    """Parsar ENTSO-E XML, hanterar valutaomvandling och fyller i saknade intervall."""
    root = ET.fromstring(xml_data)
    ns_uri = root.tag.split("}")[0].strip("{") if "}" in root.tag else ""
    ns = {"ns": ns_uri} if ns_uri else {}

    def find_all(elem, path):
        return elem.findall(path, ns) if ns else elem.findall(path.replace("ns:", ""))

    def find_one(elem, path):
        return elem.find(path, ns) if ns else elem.find(path.replace("ns:", ""))

    periods = []  # (start, end, step, prices)

    for ts in find_all(root, ".//ns:TimeSeries"):
        curr_elem = find_one(ts, "ns:currency_Unit.name")
        source_currency = curr_elem.text.strip() if curr_elem is not None else "EUR"

        for period in find_all(ts, "ns:Period"):
            start_str = find_one(period, "ns:timeInterval/ns:start").text
            end_str = find_one(period, "ns:timeInterval/ns:end").text
            resolution = find_one(period, "ns:resolution").text

            start_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))

            if resolution == "PT15M":
                step = timedelta(minutes=15)
            elif resolution == "PT60M":
                step = timedelta(hours=1)
            else:
                raise ValueError(f"Okänd upplösning: {resolution}")

            total_steps = int((end_dt - start_dt) / step)

            points = {}
            for point in find_all(period, "ns:Point"):
                pos = int(find_one(point, "ns:position").text)
                amount = float(find_one(point, "ns:price.amount").text)
                points[pos] = amount

            prices = []
            last_price_mwh = None
            for pos in range(1, total_steps + 1):
                if pos in points:
                    last_price_mwh = points[pos]
                if last_price_mwh is None:
                    continue

                slot_start = start_dt + step * (pos - 1)
                slot_end = slot_start + step

                local_mwh = convert_currency(last_price_mwh, source_currency, target_currency, eur_rates)
                local_kwh = local_mwh / 1000.0

                prices.append({
                    "start": slot_start.isoformat().replace("+00:00", "Z"),
                    "end": slot_end.isoformat().replace("+00:00", "Z"),
                    "price_kwh": round(local_kwh, 5),
                })

            periods.append((start_dt, end_dt, step, prices))

    # Om flera serier med olika upplösning täcker samma tid: behåll den som är
    # SDAC:s upplösning för leveransdygnet och släng de andra. Finns bara en, behålls den.
    prices = []
    for start_dt, end_dt, step, period_prices in periods:
        want = preferred_step(start_dt)
        if step != want and any(
            q_step == want and q_start < end_dt and start_dt < q_end
            for q_start, q_end, q_step, _ in periods
        ):
            continue
        prices.extend(period_prices)

    unique_prices = {item["start"]: item for item in prices}
    return [unique_prices[k] for k in sorted(unique_prices.keys())]


def fetch_custom_period(
    token: str,
    eic_code: str,
    target_currency: str,
    eur_rates: dict[str, float],
    period_start: datetime,
    period_end: datetime,
) -> list[dict]:
    """Hämtar priser från ENTSO-E för ett valfritt tidsintervall."""
    params = {
        "documentType": "A44",
        "in_Domain": eic_code,
        "out_Domain": eic_code,
        "periodStart": period_start.strftime("%Y%m%d%H%M"),
        "periodEnd": period_end.strftime("%Y%m%d%H%M"),
        "securityToken": token,
    }

    url = f"https://web-api.tp.entsoe.eu/api?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "EnergyPriceFetcher/1.0"})

    with urllib.request.urlopen(req, timeout=60) as response:
        xml_content = response.read().decode("utf-8")

    return parse_entsoe_xml(xml_content, target_currency, eur_rates)


def is_complete_file(path: str, day_date) -> bool:
    """Sant om filen täcker 00:00 UTC till nästa dags 00:00 UTC obrutet och utan dubbletter."""
    try:
        with open(path, encoding="utf-8") as f:
            prices = json.load(f)["prices"]
    except (OSError, ValueError, KeyError):
        return False

    t = datetime.combine(day_date, datetime.min.time(), tzinfo=timezone.utc)
    day_end = t + timedelta(days=1)
    try:
        for p in prices:
            if datetime.fromisoformat(p["start"].replace("Z", "+00:00")) != t:
                return False
            t = datetime.fromisoformat(p["end"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    return t == day_end


def main():
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        raise RuntimeError("Miljövariabeln ENTSOE_TOKEN saknas!")

    eur_rates = get_eur_exchange_rates()
    now_utc = datetime.now(timezone.utc)

    # Bestäm vilka datum som ska hämtas
    historical_mode = bool(CUSTOM_START_DATE and CUSTOM_END_DATE)
    if historical_mode:
        start_date_obj = datetime.strptime(CUSTOM_START_DATE, "%Y-%m-%d").date()
        end_date_obj = datetime.strptime(CUSTOM_END_DATE, "%Y-%m-%d").date()

        valid_dates = []
        curr = start_date_obj
        while curr <= end_date_obj:
            valid_dates.append(curr)
            curr += timedelta(days=1)

        print(f"Kör historiskt läge från {CUSTOM_START_DATE} till {CUSTOM_END_DATE} (delas upp i 3-månadersblock)...")
    else:
        # Gårdagen tas med så att dess sista timme(ar) fylls i även om gårdagens körning uteblev
        today_utc = now_utc.date()
        start_date_obj = today_utc - timedelta(days=1)
        end_date_obj = today_utc + timedelta(days=1)
        valid_dates = [start_date_obj, today_utc, end_date_obj]

    success_count = 0

    for zone_dir, (country_code, currency, eic_code) in ZONES.items():
        print(f"\nHämtar {zone_dir} ({country_code}, {currency})...")

        all_zone_prices = []

        # Dela upp perioden i intervall om ca 90 dagar (3 månader) för att undvika HTTP 400
        chunk_start_date = start_date_obj
        while chunk_start_date <= end_date_obj:
            chunk_end_date = min(chunk_start_date + timedelta(days=90), end_date_obj + timedelta(days=1))

            chunk_api_start = datetime.combine(chunk_start_date, datetime.min.time(), tzinfo=timezone.utc)
            chunk_api_end = datetime.combine(chunk_end_date, datetime.min.time(), tzinfo=timezone.utc)

            try:
                print(f"  -> Hämtar block: {chunk_start_date} till {chunk_end_date}...")
                prices = fetch_custom_period(
                    token, eic_code, currency, eur_rates, chunk_api_start, chunk_api_end
                )
                if prices:
                    all_zone_prices.extend(prices)
            except urllib.error.HTTPError as e:
                print(f"  Varning: HTTP-fel {e.code} för {zone_dir} i intervallet {chunk_start_date} -> {chunk_end_date}.")
            except Exception as e:
                print(f"  Varning: Kunde inte hämta block för {zone_dir}: {e}")

            # Flytta fram startdatumet 90 dagar för nästa block
            chunk_start_date += timedelta(days=90)
            time.sleep(0.3)

        # Grannblock kan innehålla samma leveransdygn (ENTSO-E svarar med hela dygn)
        all_zone_prices = sorted({p["start"]: p for p in all_zone_prices}.values(), key=lambda p: p["start"])

        if not all_zone_prices:
            print(f"Varning: Inga priser hittades överhuvudtaget för {zone_dir}.")
            continue

        # Sortera och filtrera per dag för zonen
        prices_by_day: dict[datetime.date, list[dict]] = {}
        for item in all_zone_prices:
            slot_utc = datetime.fromisoformat(item["start"].replace("Z", "+00:00"))
            if slot_utc.date() in valid_dates:
                prices_by_day.setdefault(slot_utc.date(), []).append(item)

        if not prices_by_day:
            print(f"Varning: Inga giltiga dagpriser inom det valda intervallet för {zone_dir}.")
            continue

        # Spara filerna per dag för zonen
        saved_count = 0
        for day_date, day_prices in sorted(prices_by_day.items()):
            year_str = day_date.strftime("%Y")
            month_str = day_date.strftime("%m")
            date_str = day_date.strftime("%Y-%m-%d")

            dir_path = os.path.join(zone_dir, year_str, month_str)
            os.makedirs(dir_path, exist_ok=True)
            output_file = os.path.join(dir_path, f"{date_str}.json")

            # Dagligt läge: skriv inte över en fil som redan är komplett
            if not historical_mode and is_complete_file(output_file, day_date):
                continue

            payload = {
                "zone": zone_dir,
                "country": country_code,
                "date": date_str,
                "timezone": "UTC",
                "currency": currency,
                "unit": "kWh",
                "count": len(day_prices),
                "prices": day_prices,
            }

            with open(output_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            saved_count += 1

        print(f"-> Sparade {saved_count} dagars filer för {zone_dir} ({len(prices_by_day) - saved_count} redan kompletta).")
        success_count += 1
        time.sleep(0.4)

    if success_count == 0:
        raise RuntimeError("Kunde inte hämta data för något enda elområde!")

    print(f"\nKlart! Uppdaterade {success_count} av {len(ZONES)} områden.")


if __name__ == "__main__":
    main()
