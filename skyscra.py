"""
        //////////////////  SKYSCRAPY /////////////////////////////
        Scrapes event data and publishes it to a GitHub Gist
"""

import os
import re
import json
import time
import requests
from datetime import datetime
from collections import defaultdict
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# =================================================================
# /////////////////// CONFIGURATION
# =================================================================

GIST_ID = os.environ.get("GIST_ID")
GIST_TOKEN = os.environ.get("GIST_TOKEN")   # never hardcode this
GIST_FILENAME = "events.json"

MASTER_URL = os.environ.get("MASTER_URL")

# --- LOCALE ---
FALLBACK_DATE = "01.01.0001"
WEEKDAY_FR = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
MONTH_FR = {
    1: "Janvier", 2: "Février", 3: "Mars", 4: "Avril", 5: "Mai", 6: "Juin",
    7: "Juillet", 8: "Août", 9: "Septembre", 10: "Octobre", 11: "Novembre", 12: "Décembre"
}

# ============================================
# GITHUB GIST HANDLER
# ============================================

def update_gist(data: dict, retries: int = 3, delay: int = 5) -> bool:
    content = json.dumps(data, ensure_ascii=False, indent=2)

    # Local copy, so a failed upload doesn't lose the scrape
    with open(GIST_FILENAME, "w", encoding="utf-8") as f:
        f.write(content)

    url = f"https://api.github.com/gists/{GIST_ID}"
    headers = {
        "Authorization": f"Bearer {GIST_TOKEN}",
        "Accept": "application/vnd.github+json",
    }
    payload = {"files": {GIST_FILENAME: {"content": content}}}

    for attempt in range(1, retries + 1):
        try:
            response = requests.patch(url, headers=headers, json=payload, timeout=30)
            response.raise_for_status()
            print("✅ Gist updated.")
            return True
        except requests.exceptions.RequestException as e:
            print(f"❌ Attempt {attempt}/{retries} failed: {e}")
            if attempt < retries:
                time.sleep(delay)
    return False

# ===============================================
#  DATE UTILITIES
# ===============================================

def format_date_fr(dt: datetime) -> str:
    return f"{WEEKDAY_FR[dt.weekday()]} {dt.day} {MONTH_FR[dt.month]} {dt.year}"

def parse_iso_date_str(s: str):
    m = re.search(r"(\d{4})[-/](\d{2})[-/](\d{2})", s or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None

def parse_fr_date_string(s: str):
    pattern = r"(Lundi|Mardi|Mercredi|Jeudi|Vendredi|Samedi|Dimanche)\s+(\d{1,2})\s+([A-Za-zÀ-ÿ]+)\s+(\d{4})"
    m = re.search(pattern, s or "", flags=re.IGNORECASE)
    if not m:
        return None
    month_name = m.group(3).lower()
    month_num = next((n for n, name in MONTH_FR.items() if name.lower() == month_name), None)
    if not month_num:
        return None
    try:
        return datetime(int(m.group(4)), month_num, int(m.group(2)))
    except ValueError:
        return None

# =========================================
#  SCRAPING LOGIC
# =========================================

def fetch_page_content(url, wait_ms=1000):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(wait_ms)
        html_content = page.content()
        browser.close()
        return html_content

def extract_title(soup):
    for tag in ("h1", "h2"):
        el = soup.find(tag)
        if el and el.get_text(strip=True):
            return el.get_text(" ", strip=True)
    return "NA"

def extract_exposants(soup):
    txt = soup.get_text(" ", strip=True)
    m = re.search(r"(\d+)\s*exposants", txt, flags=re.IGNORECASE)
    return int(m.group(1)) if m else -1

def _normalize_paris_zip(city_part: str) -> str:
    match = re.search(r"Paris\s*(\d+)", city_part, re.IGNORECASE)
    if match:
        district_num = int(match.group(1))
        if 1 <= district_num <= 20:
            return f"750{district_num:02d} Paris"
    return city_part.strip()

def extract_address(soup):
    section = soup.find("section", attrs={"x-ref": "locationSection"})
    raw_text = section.get_text(" ", strip=True) if section else ""
    if "Accès" in raw_text and "Itinéraire" in raw_text:
        raw_text = raw_text.split("Accès", 1)[1].split("Itinéraire", 1)[0].strip()
    parts = [p.strip() for p in raw_text.split(",") if p.strip()]
    if not parts:
        return "NA"
    parts[-1] = _normalize_paris_zip(parts[-1])
    dedup = [p for i, p in enumerate(parts) if i == 0 or p != parts[i - 1]]
    return ", ".join(dedup)

def extract_ville_from_address(address: str):
    if not address or address == "NA":
        return "NA"
    parts = [p.strip() for p in address.split(",") if p.strip()]
    return parts[-1] if parts else "NA"

def extract_date(soup):
    pattern = r"(Lundi|Mardi|Mercredi|Jeudi|Vendredi|Samedi|Dimanche)\s+\d{1,2}\s+[A-Za-zÀ-ÿ]+\s+\d{4}"
    time_tag = soup.find("time")
    if time_tag:
        text = time_tag.get_text(" ", strip=True)
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            return m.group(0).strip()
        dt = parse_iso_date_str(time_tag.get("datetime") or text)
        if dt:
            return format_date_fr(dt)
    m = re.search(pattern, soup.get_text(" ", strip=True), flags=re.IGNORECASE)
    return m.group(0).strip() if m else FALLBACK_DATE

def group_and_sort(manifs):
    grouped = defaultdict(list)
    for m in manifs:
        grouped[m["ManifDate"]].append(m)
    sorted_dates = sorted(grouped, key=lambda d: parse_fr_date_string(d) or datetime.min, reverse=True)
    return {d: sorted(grouped[d], key=lambda x: x.get("Exposants", -1), reverse=True) for d in sorted_dates}

# ===========================================
# /////////////// RUN IT ////////////////
# ===========================================

def main():
    missing = [n for n in ("MASTER_URL", "GIST_ID", "GIST_TOKEN") if not os.environ.get(n)]
    if missing:
        raise SystemExit(f"❌ Missing environment variables: {', '.join(missing)}")

    print("Starting Vide-Greniers Scraper...")
    print(f"Target URL: {MASTER_URL}")

    master_soup = BeautifulSoup(fetch_page_content(MASTER_URL), "html.parser")
    links = list({
        requests.compat.urljoin("https://vide-greniers.org", a["href"])
        for a in master_soup.find_all("a", href=True) if "/evenement/" in a["href"]
    })
    print(f"[{len(links)}] Found event links.")

    manifs = []
    for link in links:
        print(f"\nScraping: {link}")
        try:
            soup = BeautifulSoup(fetch_page_content(link), "html.parser")
            address = extract_address(soup)
            manif = {
                "Titre": extract_title(soup),
                "Exposants": extract_exposants(soup),
                "Adresse": address,
                "Ville": extract_ville_from_address(address),
                "ManifDate": extract_date(soup),
                "ManifLink": link
            }
            manifs.append(manif)
            print(f"  -> {manif['Titre']} ({manif['ManifDate']})")
        except Exception as e:
            print(f"Error extracting {link}: {e}")

    if not manifs:
        raise SystemExit("❌ No events scraped; keeping the existing data.")
    if not update_gist(group_and_sort(manifs)):
        raise SystemExit(1)
    print("\n✅ [SkyScrap] Scraping complete.")

if __name__ == "__main__":
    main()
