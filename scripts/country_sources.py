#!/usr/bin/env python3
"""Resolve service-country pairs from official country pages and availability lists."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from expand import (
    AMAZON_TLDS,
    APPLE_SERVICES,
    add_plan_to_service,
    apple_locale,
    blank_price,
    country_index,
    country_registry,
    coverage_report,
    discover_services,
    mark_existing_availability,
    seek_candidates,
)
from update_catalog import chrome_dump, http_get, load_page, load_page_fast, visible_text

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "catalog.json"
REPORT_PATH = ROOT / "data" / "update-report.json"
COVERAGE_PATH = ROOT / "data" / "coverage.json"
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")

MAX_AVAILABILITY_URL = "https://help.hbomax.com/us/Answer/Detail/000002518"
GOOGLE_ONE_AVAILABILITY_URL = "https://support.google.com/googleone/answer/9080668?hl=en"
PLAY_LISTINGS = {
    "spotify": "com.spotify.music",
    "yt": "com.google.android.youtube",
    "disney": "com.disney.disneyplus",
    "goog1": "com.google.android.apps.subscriptions.red",
    "netflix": "com.netflix.mediaclient",
}

NAME_ALIASES = {
    "türkiye": "Turkey",
    "turkiye": "Turkey",
    "antigua & barbuda": "Antigua and Barbuda",
    "trinidad & tobago": "Trinidad and Tobago",
    "bosnia & herzegovina": "Bosnia and Herzegovina",
    "st. vincent and the grenadines": "St. Vincent and The Grenadines",
    "saint vincent and the grenadines": "St. Vincent and The Grenadines",
    "saint kitts and nevis": "St. Kitts and Nevis",
    "macau": "Macao",
    "micronesia": "Micronesia, Federated States of",
    "micronesia (federated states of)": "Micronesia, Federated States of",
    "cabo verde": "Cape Verde",
    "macedonia": "North Macedonia",
    "ivory coast": "Ivory Coast",
    "côte d'ivoire": "Ivory Coast",
    "czech republic": "Czech Republic",
    "czechia": "Czech Republic",
    "south korea": "South Korea",
    "korea": "South Korea",
}

# A bare "$" is accepted only when the country itself uses a dollar currency
# and the official country page is the source. Other "$" pages must say USD.
DOLLAR_CURRENCIES = {
    "USD", "AUD", "CAD", "NZD", "SGD", "HKD", "XCD", "BSD", "BBD", "BZD",
    "BMD", "KYD", "FJD", "JMD", "TTD", "GYD", "SRD", "NAD", "BND", "SBD", "LRD",
}

SYMBOL_CURRENCY = (
    ("US$", "USD"), ("A$", "AUD"), ("AU$", "AUD"), ("CA$", "CAD"), ("C$", "CAD"),
    ("NZ$", "NZD"), ("HK$", "HKD"), ("S$", "SGD"), ("NT$", "TWD"), ("MX$", "MXN"),
    ("R$", "BRL"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR"), ("₩", "KRW"),
    ("¥", "JPY"), ("₱", "PHP"), ("฿", "THB"), ("₪", "ILS"), ("₺", "TRY"),
    ("zł", "PLN"), ("Kč", "CZK"), ("Ft", "HUF"), ("lei", "RON"), ("RM", "MYR"),
    ("Rp", "IDR"),
)

CODE_CURRENCY = (
    "USD", "EUR", "GBP", "AUD", "CAD", "NZD", "SGD", "HKD", "JPY", "KRW", "INR",
    "BRL", "MXN", "CHF", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "TRY",
    "ZAR", "TWD", "THB", "PHP", "IDR", "MYR", "AED", "SAR", "ILS", "ARS", "CLP",
    "COP", "PEN", "UYU", "QAR", "KWD", "BHD", "OMR", "JOD", "EGP", "MAD", "NGN",
    "KES", "GHS", "PKR", "BDT", "LKR", "VND", "UAH", "KZT", "RSD", "BGN", "ISK",
    "DZD", "IQD",
)


def log(message: str) -> None:
    print(message, flush=True)


def parse_amount(raw: str) -> float | None:
    text = raw.strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        left, right = text.rsplit(",", 1)
        if len(right) == 2:
            text = left.replace(",", "") + "." + right
        else:
            text = text.replace(",", "")
    try:
        amount = float(text)
    except ValueError:
        return None
    if amount <= 0 or amount > 10000000:
        return None
    return amount


def currency_from_token(token: str, country: dict, page_text: str) -> str | None:
    token = token.strip()
    upper = token.upper()
    if upper in CODE_CURRENCY:
        return upper
    for symbol, code in SYMBOL_CURRENCY:
        if token == symbol or token.startswith(symbol):
            if code == "JPY" and country.get("currency") == "CNY":
                return "CNY"
            return code
    if token == "R" and country.get("currency") == "ZAR":
        return "ZAR"
    if token in {"$", "kr", "kr.", "Rs", "TL"}:
        if token == "$":
            if "USD" in page_text or "US$" in page_text:
                return "USD"
            if country.get("currency") in DOLLAR_CURRENCIES:
                return country["currency"]
            return None
        if token in {"kr", "kr."} and country.get("currency") in {"SEK", "NOK", "DKK", "ISK"}:
            return country["currency"]
        if token == "TL" and country.get("currency") == "TRY":
            return "TRY"
        if token == "Rs" and country.get("currency") in {"INR", "PKR", "LKR", "NPR"}:
            return country["currency"]
    return None


PRICE_RE = re.compile(
    r"(?P<pre>US\$|A\$|AU\$|CA\$|C\$|NZ\$|HK\$|S\$|NT\$|MX\$|R\$|€|£|₹|₩|¥|₱|฿|₪|₺|\$|RM|Rp|Rs\.?|"
    r"USD|EUR|GBP|CHF|DZD|EGP|IQD|JOD|MAD|QAR|SAR|AED|CLP|ZAR)"
    r"\s*(?P<amt1>[0-9][0-9.,]*)"
    r"|(?P<amt2>[0-9][0-9.,]*)\s*"
    r"(?P<post>€|£|zł|Kč|Ft|lei|kr\.?|TL|USD|EUR|GBP|AUD|CAD|CHF|SEK|NOK|DKK|PLN|DZD|EGP|IQD|JOD|MAD|QAR|SAR|AED|CLP)"
)


def iter_prices(text: str):
    for match in PRICE_RE.finditer(text):
        raw = match.group("amt1") or match.group("amt2")
        token = match.group("pre") or match.group("post") or ""
        amount = parse_amount(raw or "")
        if amount is None:
            continue
        yield match.start(), match.end(), amount, token


def canonical_name(name: str, index: dict) -> str | None:
    cleaned = re.sub(r"\s+", " ", name).strip(" .")
    alias = NAME_ALIASES.get(cleaned.lower())
    country = index.get((alias or cleaned).lower())
    return country["name"] if country else None


def listed_countries(text: str, index: dict) -> set[str]:
    found = set()
    # Split on commas and the word "and" while keeping multi-word names intact enough
    # to match registry names and aliases.
    for country in index.values():
        names = [country["name"], *(country.get("aliases") or [])]
        for alias, canonical in NAME_ALIASES.items():
            if canonical == country["name"]:
                names.append(alias)
        for name in names:
            if len(name) < 4 and name.lower() not in {"chad", "cuba", "fiji", "iran", "iraq", "laos", "mali", "niue", "oman", "peru", "togo"}:
                continue
            if re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text, re.I):
                found.add(country["name"])
    return found


def fetch_text(url: str) -> tuple[str, str]:
    page = load_page_fast(url)
    if not page.get("ok"):
        return "", url
    return page.get("text") or "", page.get("final_url") or url


def apply_availability_lists(catalog: dict, today: str, summary: dict) -> None:
    registry = country_registry()
    index = country_index(registry)
    audits = {audit["id"]: audit for audit in catalog.get("audits") or []}

    max_text, max_final = fetch_text(MAX_AVAILABILITY_URL)
    start = max_text.find("Here's where HBO Max is currently available")
    section = max_text[start:start + 4500] if start >= 0 else ""
    max_names = listed_countries(section, index) if "currently available" in section else set()
    summary["maxAvailabilityListed"] = len(max_names)
    if len(max_names) >= 40 and "max" in audits:
        audit = audits["max"]
        priced = {price.get("country") for price in audit.get("prices") or []}
        availability = audit.setdefault("availability", {})
        marked = 0
        for country in registry["countries"]:
            name = country["name"]
            if name in priced or name in max_names:
                continue
            current = (availability.get(name) or {}).get("status")
            if current in {"available", "unavailable"}:
                continue
            availability[name] = {
                "status": "unavailable",
                "checkedAt": today,
                "sourceUrl": max_final,
                "reason": "Official HBO Max availability page lists the countries where HBO Max is currently available, and this country is not on that list.",
            }
            marked += 1
        summary["maxUnavailable"] = marked
        summary["sourcesWorked"].append("HBO Max official availability list")
    else:
        summary["maxUnavailable"] = 0

    g1_text, g1_final = fetch_text(GOOGLE_ONE_AVAILABILITY_URL)
    start = g1_text.find("fully supported")
    end = g1_text.find("Review account-based", start)
    section = g1_text[start:end] if start >= 0 and end > start else ""
    g1_names = listed_countries(section, index) if section else set()
    summary["googleOneAvailabilityListed"] = len(g1_names)
    if len(g1_names) >= 40 and "goog1" in audits:
        audit = audits["goog1"]
        priced = {price.get("country") for price in audit.get("prices") or []}
        availability = audit.setdefault("availability", {})
        marked = 0
        for country in registry["countries"]:
            name = country["name"]
            if name in priced or name in g1_names:
                continue
            current = (availability.get(name) or {}).get("status")
            if current in {"available", "unavailable"}:
                continue
            availability[name] = {
                "status": "unavailable",
                "checkedAt": today,
                "sourceUrl": g1_final,
                "reason": "Official Google One help page lists the countries where Google One is fully supported, and this country is not on that list.",
            }
            marked += 1
        summary["googleOneUnavailable"] = marked
        summary["sourcesWorked"].append("Google One official availability list")
    else:
        summary["googleOneUnavailable"] = 0
    summary["googleOneSupported"] = sorted(g1_names)


def record_plans(catalog: dict, audit: dict, country: dict, plans: list[dict], source: str, currency: str, today: str, note: str) -> int:
    if not plans or not currency:
        return 0
    added = 0
    existing = {(price.get("country"), price.get("tierId"), price.get("billing")) for price in audit.get("prices") or []}
    for plan in plans:
        key = (country["name"], plan["tierId"], plan.get("billing") or "monthly")
        if key in existing:
            continue
        record = blank_price(country, plan, source, today, audit["id"])
        record["currency"] = currency
        record["notes"] = note
        audit.setdefault("prices", []).append(record)
        add_plan_to_service(catalog, audit["id"], plan)
        existing.add(key)
        added += 1
    if added:
        audit.setdefault("availability", {})[country["name"]] = {
            "status": "available",
            "checkedAt": today,
            "sourceUrl": source,
        }
    return added


def disney_plans(text: str, country: dict) -> tuple[list[dict], str | None]:
    plans = []
    currency = None
    faq = text
    marker = re.search(r"How much does Disney\+|Disney\+ plans|plans:", text, re.I)
    if marker:
        faq = text[marker.start(): marker.start() + 1800]
    patterns = (
        ("premium", "Premium", r"Premium\s*\(([^)]{0,180})\)"),
        ("standard", "Standard", r"(?<!with Ads )(?<!With Ads )Standard\s*\(([^)]{0,180})\)"),
        ("standardwithads", "Standard with Ads", r"Standard With Ads\s*\(([^)]{0,160})\)"),
        ("withads", "With Ads", r"(?:Disney\+ )?With Ads\s*\(([^)]{0,160})\)"),
        ("withoutads", "Without Ads", r"Without Ads\s*\(([^)]{0,160})\)"),
    )
    for tier_id, tier_name, pattern in patterns:
        match = re.search(pattern, faq, re.I)
        if not match:
            continue
        window = match.group(1)
        monthly = None
        annual = None
        for _start, end, amount, token in iter_prices(window):
            tail = window[end:end + 28].lower()
            code = currency_from_token(token, country, text)
            if not code:
                continue
            if re.search(r"saver|6-month|6 month", tail):
                continue
            if re.search(r"/\s*month|per month|/month|/\s*mes|mois", tail) and monthly is None:
                monthly = (amount, code)
            elif re.search(r"/\s*year|per year|/year|/\s*año|annum", tail) and annual is None:
                annual = (amount, code)
        if monthly:
            plans.append({"tierId": tier_id, "tierName": tier_name, "amount": monthly[0], "billing": "monthly"})
            currency = monthly[1]
        if annual:
            plans.append({"tierId": tier_id + "annual", "tierName": tier_name + " annual", "amount": annual[0], "billing": "annual"})
            currency = annual[1]
    if any(plan["tierId"] == "standardwithads" for plan in plans):
        plans = [plan for plan in plans if not plan["tierId"].startswith("withads")]
    if not plans:
        sentence = re.search(
            r"\$([0-9]+(?:\.[0-9]{2})?)/month on Disney\+ Standard with Ads,\s*\$([0-9]+(?:\.[0-9]{2})?)/month(?: or \$([0-9]+(?:\.[0-9]{2})?)/year)? on Disney\+ Standard,\s*or \$([0-9]+(?:\.[0-9]{2})?)/month(?: or \$([0-9]+(?:\.[0-9]{2})?)/year)? on Disney\+ Premium",
            text,
        )
        if sentence and country.get("currency") in DOLLAR_CURRENCIES:
            currency = country["currency"]
            plans = [
                {"tierId": "standardwithads", "tierName": "Standard with Ads", "amount": float(sentence.group(1)), "billing": "monthly"},
                {"tierId": "standard", "tierName": "Standard", "amount": float(sentence.group(2)), "billing": "monthly"},
                {"tierId": "premium", "tierName": "Premium", "amount": float(sentence.group(4)), "billing": "monthly"},
            ]
            if sentence.group(3):
                plans.append({"tierId": "standardannual", "tierName": "Standard annual", "amount": float(sentence.group(3)), "billing": "annual"})
            if sentence.group(5):
                plans.append({"tierId": "premiumannual", "tierName": "Premium annual", "amount": float(sentence.group(5)), "billing": "annual"})
    if not plans:
        faq_match = re.search(r"How much does Disney\+ cost\?.{0,900}", text, re.I | re.S)
        faq = faq_match.group(0) if faq_match else ""
        plan_patterns = (
            ("standardwithads", "Standard with Ads", r"Standard with Ads(?: Plans)? are at\s*"),
            ("standard", "Standard", r"Standard Plans are at\s*"),
            ("premium", "Premium", r"Premium Plans are at\s*"),
        )
        for tier_id, tier_name, pattern in plan_patterns:
            match = re.search(pattern, faq, re.I)
            if not match:
                continue
            window = faq[match.end(): match.end() + 80]
            next_plan = re.search(r"Disney\+|Standard|Premium", window)
            if next_plan:
                window = window[: next_plan.start()]
            monthly = annual = None
            for _start, end, amount, token in iter_prices(window):
                tail = window[end:end + 16].lower()
                code = currency_from_token(token, country, text)
                if not code:
                    continue
                if monthly is None and re.search(r"/\s*month|per month|a month", tail):
                    monthly = (amount, code)
                elif annual is None and re.search(r"/\s*year|per year|a year", tail):
                    annual = (amount, code)
            if monthly:
                plans.append({"tierId": tier_id, "tierName": tier_name, "amount": monthly[0], "billing": "monthly"})
                currency = monthly[1]
            if annual:
                plans.append({"tierId": tier_id + "annual", "tierName": tier_name + " annual", "amount": annual[0], "billing": "annual"})
                currency = annual[1]
        single = re.search(r"subscription costs\s+", faq, re.I)
        if not plans and single:
            window = faq[single.end(): single.end() + 90]
            monthly = annual = None
            for _start, end, amount, token in iter_prices(window):
                tail = window[end:end + 16].lower()
                code = currency_from_token(token, country, text)
                if not code:
                    continue
                if monthly is None and re.search(r"a month|/\s*month|per month", tail):
                    monthly = (amount, code)
                elif annual is None and re.search(r"a year|/\s*year|per year", tail):
                    annual = (amount, code)
            if monthly:
                plans.append({"tierId": "standard", "tierName": "Disney+", "amount": monthly[0], "billing": "monthly"})
                currency = monthly[1]
            if annual:
                plans.append({"tierId": "annual", "tierName": "Disney+ annual", "amount": annual[0], "billing": "annual"})
                currency = annual[1]
        zar = re.search(r"subscription costs\s+R\s*([0-9][0-9.,]*)\s+a month(?:\s+or\s+R\s*([0-9][0-9.,]*)\s+a year)?", faq, re.I)
        if not plans and zar and country.get("currency") == "ZAR":
            plans.append({"tierId": "standard", "tierName": "Disney+", "amount": parse_amount(zar.group(1)), "billing": "monthly"})
            currency = "ZAR"
            if zar.group(2):
                plans.append({"tierId": "annual", "tierName": "Disney+ annual", "amount": parse_amount(zar.group(2)), "billing": "annual"})
    if not plans:
        japan = re.search(r"Standard plan is available for\s*¥\s*([0-9,]+)\s*/\s*month.*?Premium plan is available for\s*¥\s*([0-9,]+)\s*/\s*month", text, re.I | re.S)
        if japan and country["iso2"] == "JP":
            currency = "JPY"
            plans = [
                {"tierId": "standard", "tierName": "Standard", "amount": parse_amount(japan.group(1)), "billing": "monthly"},
                {"tierId": "premium", "tierName": "Premium", "amount": parse_amount(japan.group(2)), "billing": "monthly"},
            ]
    return [plan for plan in plans if plan.get("amount")], currency


def max_plans(text: str, country: dict) -> tuple[list[dict], str | None]:
    if re.search(r"\b12x\b|prepaid annually", text, re.I) and not re.search(r"/\s*month|/\s*year", text, re.I):
        return [], None
    plans = []
    currency = None
    labels = (
        ("basicwithads", "Basic with Ads", r"Basic With Ads"),
        ("standardwithads", "Standard with Ads", r"Standard With Ads"),
        ("standard", "Standard", r"(?<!With Ads )(?<!with Ads )(?<!Ads )\bStandard\b"),
        ("premium", "Premium", r"\bPremium\b"),
        ("platinum", "Platinum", r"\bPlatino\b|\bPlatinum\b"),
    )
    for tier_id, tier_name, label in labels:
        for match in re.finditer(label, text, re.I):
            window = text[match.end(): match.end() + 70]
            if re.match(r"\s*With Ads\b", window, re.I):
                continue
            if re.search(r"prepaid annually|12x|saver|RTL\+|bundle", window, re.I):
                continue
            if re.search(r"RTL\+|bundle", text[max(0, match.start() - 40): match.start()], re.I):
                continue
            found = None
            for _start, end, amount, token in iter_prices(window):
                tail = window[end:end + 18].lower()
                code = currency_from_token(token, country, text)
                if not code:
                    continue
                if re.search(r"/\s*month|/month|/mes|/\s*mes", tail):
                    found = (amount, code, "monthly")
                    break
                if re.search(r"/\s*year|/year|/año", tail):
                    found = (amount, code, "annual")
                    break
            if found:
                billing = found[2]
                suffix = " annual" if billing == "annual" else ""
                plans.append({
                    "tierId": tier_id + ("annual" if billing == "annual" else ""),
                    "tierName": tier_name + suffix,
                    "amount": found[0],
                    "billing": billing,
                })
                currency = found[1]
                break
    # Drop a bare "Standard" hit that is really "Standard with Ads".
    cleaned = []
    seen = set()
    for plan in plans:
        if plan["tierId"] in seen:
            continue
        seen.add(plan["tierId"])
        cleaned.append(plan)
    return cleaned, currency


def microsoft_plans(text: str, country: dict) -> tuple[list[dict], str | None]:
    plans = []
    currency = None
    labels = (
        ("personal", "Microsoft 365 Personal", r"Microsoft 365 (?:Personal|Personnel|Single|Bireysel)"),
        ("family", "Microsoft 365 Family", r"Microsoft 365 (?:Family|Famille|Familie|Aile)"),
        ("premium", "Microsoft 365 Premium", r"Microsoft 365 Premium"),
    )
    for tier_id, tier_name, label in labels:
        match = None
        for candidate in re.finditer(label, text, re.I):
            window = text[candidate.end(): candidate.end() + 180]
            if list(iter_prices(window)):
                match = candidate
                break
        if not match:
            continue
        window = text[match.end(): match.end() + 180]
        monthly = annual = None
        found = [(start, end, amount, token) for start, end, amount, token in iter_prices(window)]
        for index, (_start, end, amount, token) in enumerate(found):
            tail = window[end:end + 42].lower()
            code = currency_from_token(token, country, text)
            if not code:
                continue
            promo = re.match(r"\s*/?\s*(?:first month|premier mois|erster monat|first year|première année|erstes jahr)", tail)
            if promo:
                continue
            next_tail = window[found[index + 1][1]: found[index + 1][1] + 28].lower() if index + 1 < len(found) else ""
            if monthly is None and (re.search(r"/\s*month|/month|/mois|/monat|miesiąc|/mes", tail) or re.search(r"first month|premier mois|erster monat", next_tail)):
                monthly = (amount, code)
            elif annual is None and (re.search(r"/\s*year|/year|/an\b|/jahr|/rok|/año", tail) or re.search(r"first year|première année|erstes jahr", next_tail)):
                annual = (amount, code)
        if monthly:
            plans.append({"tierId": tier_id, "tierName": tier_name, "amount": monthly[0], "billing": "monthly"})
            currency = monthly[1]
        if annual:
            plans.append({"tierId": tier_id + "annual", "tierName": tier_name + " annual", "amount": annual[0], "billing": "annual"})
            currency = annual[1]
    return plans, currency


def apple_plans(text: str, country: dict, service_id: str) -> tuple[list[dict], str | None]:
    plans = []
    currency = None
    if service_id == "applemusic":
        labels = (
            ("individual", "Individual", r"Individual|Einzelperson|Plan indywidualny|Individuell|personligt abonnemang|Personligt"),
            ("family", "Family", r"Family|Familie|Familjeabonnemang|Plan rodzinny"),
            ("student", "Student", r"Student|Studierende|Studentabonnemang"),
        )
    elif service_id == "appleone":
        labels = (("individual", "Individual", r"Individual"), ("family", "Family", r"Family"), ("premier", "Premier", r"Premier"))
    elif service_id == "appletv":
        labels = (("appletv", "Apple TV", r"Apple TV"),)
    else:
        labels = (("applearcade", "Apple Arcade", r"Apple Arcade"),)
    for tier_id, tier_name, label in labels:
        chosen = None
        for match in re.finditer(label, text, re.I):
            window = text[match.start(): match.start() + 240]
            local = None
            ongoing = None
            for start, end, amount, token in iter_prices(window):
                tail = window[end:end + 28].lower()
                code = currency_from_token(token, country, text)
                if not code or not re.search(r"month|mois|monat|mese|/mes|mies|månad|mo\b", tail):
                    continue
                if local is None:
                    local = (amount, code)
                if re.search(r"danach|then|after|därefter|zatím", window[max(0, start - 28):start], re.I):
                    ongoing = (amount, code)
                    break
            if ongoing:
                local = ongoing
            if local:
                chosen = local
                break
        if chosen and tier_id == "family":
            individual = next((plan["amount"] for plan in plans if plan["tierId"] == "individual"), None)
            if individual is not None and chosen[0] <= individual:
                chosen = None
                for match in re.finditer(label, text, re.I):
                    window = text[match.start(): match.start() + 280]
                    for start, end, amount, token in iter_prices(window):
                        tail = window[end:end + 28].lower()
                        code = currency_from_token(token, country, text)
                        if code and amount > individual and re.search(r"month|mois|monat|mese|/mes|mies|månad|mo\b", tail):
                            chosen = (amount, code)
                            break
                    if chosen:
                        break
        if chosen:
            plans.append({"tierId": tier_id, "tierName": tier_name, "amount": chosen[0], "billing": "monthly"})
            currency = chosen[1]
    return plans, currency


def amazon_plans(text: str, country: dict) -> tuple[list[dict], str | None]:
    plans = []
    currency = None
    monthly = re.search(r"Prime Monthly|Prime is just|membership fee|Amazon Prime", text, re.I)
    window = text[monthly.start(): monthly.start() + 500] if monthly else text
    if "8.99" not in window and "£" not in window and "€" not in window and "$" not in window:
        window = text
    found_month = found_year = None
    for _start, end, amount, token in iter_prices(window):
        tail = window[end:end + 24].lower()
        code = currency_from_token(token, country, text)
        if not code:
            continue
        if found_month is None and re.search(r"/\s*month|per month|/\s*mes|monat", tail):
            found_month = (amount, code)
        elif found_year is None and re.search(r"per year|/\s*year|/\s*jahr|annual", tail):
            found_year = (amount, code)
    if found_month:
        plans.append({"tierId": "monthly", "tierName": "Monthly", "amount": found_month[0], "billing": "monthly"})
        currency = found_month[1]
    if found_year:
        plans.append({"tierId": "annual", "tierName": "Annual", "amount": found_year[0], "billing": "annual"})
        currency = found_year[1]
    return plans, currency


def google_one_plans(text: str, country: dict) -> tuple[list[dict], str | None]:
    plans = []
    currency = None
    labels = (
        ("g100", "Basic (100 GB)", r"Basic"),
        ("g200", "Standard (200 GB)", r"Standard"),
        ("gaiplus", "Google AI Plus", r"Google AI Plus"),
        ("gaipro", "Google AI Pro", r"Google AI Pro"),
    )
    for tier_id, tier_name, label in labels:
        for match in re.finditer(label, text):
            window = text[match.start(): match.start() + 90]
            found = False
            for _start, end, amount, token in iter_prices(window):
                tail = window[end:end + 18].lower()
                code = currency_from_token(token, country, text)
                if code and re.search(r"/\s*mo|/\s*month|/month|/mois|/monat", tail):
                    plans.append({"tierId": tier_id, "tierName": tier_name, "amount": amount, "billing": "monthly"})
                    currency = code
                    found = True
                    break
            if found:
                break
    return plans, currency


def page_is_for_country(final_url: str, text: str, country: dict, needle: str) -> bool:
    if needle.lower() not in (final_url or "").lower():
        return False
    names = [country["name"], *(country.get("aliases") or [])]
    lowered = text.lower()
    return any(name.lower() in lowered for name in names if len(name) > 3) or needle.lower() in lowered


def fetch_many(urls: list[str]) -> dict[str, dict]:
    pages = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(load_page_fast, url): url for url in urls}
        for future in as_completed(futures):
            url = futures[future]
            pages[url] = future.result()
    return pages


def expand_price_pages(catalog: dict, today: str, summary: dict, render_google_one: bool = True) -> None:
    registry = country_registry()
    audits = {audit["id"]: audit for audit in catalog.get("audits") or []}
    counts = summary.setdefault("pricedBySource", {})

    def unchecked(audit, country):
        status = ((audit.get("availability") or {}).get(country["name"]) or {}).get("status") or "unchecked"
        return status == "unchecked"

    # Disney+ official country pages.
    disney = audits.get("disney")
    if disney:
        urls = []
        for country in registry["countries"]:
            if unchecked(disney, country):
                urls.append(f"https://www.disneyplus.com/en-{country['iso2'].lower()}")
        pages = fetch_many(urls)
        added_countries = 0
        for country in registry["countries"]:
            url = f"https://www.disneyplus.com/en-{country['iso2'].lower()}"
            page = pages.get(url) or {}
            if not page.get("ok"):
                continue
            final = page.get("final_url") or ""
            text = page.get("text") or ""
            if f"/en-{country['iso2'].lower()}" not in final.lower():
                continue
            if not page_is_for_country(final, text, country, f"en-{country['iso2'].lower()}"):
                continue
            plans, currency = disney_plans(text, country)
            if record_plans(catalog, disney, country, plans, final, currency or "", today, f"Official Disney+ country page published this price on {today}."):
                added_countries += 1
        counts["disneyCountryPages"] = added_countries
        if added_countries:
            summary["sourcesWorked"].append("Disney+ official country pages")
        log(f"Disney+ country pages priced {added_countries} countries")

    # HBO Max official country pages, only where the availability list says the service is offered.
    hmax = audits.get("max")
    if hmax:
        urls = []
        for country in registry["countries"]:
            status = ((hmax.get("availability") or {}).get(country["name"]) or {}).get("status")
            if status == "unavailable":
                continue
            if unchecked(hmax, country) or status == "available":
                urls.append(f"https://www.hbomax.com/{country['iso2'].lower()}/en")
                urls.append(f"https://www.hbomax.com/{country['iso2'].lower()}/es")
        pages = fetch_many(list(dict.fromkeys(urls)))
        added_countries = 0
        for country in registry["countries"]:
            if ((hmax.get("availability") or {}).get(country["name"]) or {}).get("status") == "unavailable":
                continue
            if not unchecked(hmax, country):
                continue
            for url in (f"https://www.hbomax.com/{country['iso2'].lower()}/en", f"https://www.hbomax.com/{country['iso2'].lower()}/es"):
                page = pages.get(url) or {}
                final = page.get("final_url") or ""
                text = page.get("text") or ""
                if not page.get("ok") or f"/{country['iso2'].lower()}/" not in final.lower():
                    continue
                plans, currency = max_plans(text, country)
                if record_plans(catalog, hmax, country, plans, final, currency or "", today, f"Official HBO Max country page published this price on {today}."):
                    added_countries += 1
                    break
        counts["maxCountryPages"] = added_countries
        if added_countries:
            summary["sourcesWorked"].append("HBO Max official country pages")
        log(f"HBO Max country pages priced {added_countries} countries")

    # Microsoft 365 official locale pages.
    ms = audits.get("ms365")
    if ms:
        url_for = {}
        for country in registry["countries"]:
            if not unchecked(ms, country):
                continue
            iso = country["iso2"].lower()
            locale = "en-us" if iso == "us" else "en-gb" if iso == "gb" else f"{apple_locale(country)}-{iso}"
            url_for[country["name"]] = f"https://www.microsoft.com/{locale}/microsoft-365/buy/compare-all-microsoft-365-products"
        pages = fetch_many(list(url_for.values()))
        added_countries = 0
        by_name = {country["name"]: country for country in registry["countries"]}
        for name, url in url_for.items():
            country = by_name[name]
            page = pages.get(url) or {}
            final = (page.get("final_url") or "").lower()
            locale = url.split("/")[3]
            if not page.get("ok") or f"/{locale}/" not in final:
                continue
            plans, currency = microsoft_plans(page.get("text") or "", country)
            if record_plans(catalog, ms, country, plans, page.get("final_url") or url, currency or "", today, f"Official Microsoft 365 country page published this regular price on {today}."):
                added_countries += 1
        counts["microsoftCountryPages"] = added_countries
        if added_countries:
            summary["sourcesWorked"].append("Microsoft 365 official country pages")
        log(f"Microsoft 365 country pages priced {added_countries} countries")

    # Apple official country pages.
    for service_id, slug in APPLE_SERVICES.items():
        audit = audits.get(service_id)
        if not audit:
            continue
        url_for = {}
        for country in registry["countries"]:
            if unchecked(audit, country):
                url_for[country["name"]] = f"https://www.apple.com/{apple_locale(country)}/{slug}/"
        pages = fetch_many(list(url_for.values()))
        added_countries = 0
        renders = 0
        by_name = {country["name"]: country for country in registry["countries"]}
        for name, url in url_for.items():
            country = by_name[name]
            page = pages.get(url) or {}
            final = page.get("final_url") or ""
            locale = apple_locale(country)
            if not page.get("ok") or f"/{locale}/" not in final.lower():
                continue
            plans, currency = apple_plans(page.get("text") or "", country, service_id)
            if not plans and renders < 25:
                html = chrome_dump(url)
                renders += 1
                if html:
                    rendered = visible_text(html)
                    plans, currency = apple_plans(rendered, country, service_id)
                    if plans:
                        page = {"text": rendered, "final_url": url}
            if record_plans(catalog, audit, country, plans, page.get("final_url") or url, currency or "", today, f"Official Apple country page published this price on {today}."):
                added_countries += 1
        counts[f"{service_id}CountryPages"] = added_countries
        if added_countries:
            summary["sourcesWorked"].append(f"Apple official {slug} country pages")
        log(f"Apple {service_id} country pages priced {added_countries} countries")

    # Amazon Prime official marketplace pages.
    amazon = audits.get("amazon")
    if amazon:
        url_for = {}
        for country in registry["countries"]:
            tld = AMAZON_TLDS.get(country["iso2"])
            if tld and unchecked(amazon, country):
                url_for[country["name"]] = f"https://www.amazon.{tld}/amazonprime"
        pages = fetch_many(list(url_for.values()))
        added_countries = 0
        by_name = {country["name"]: country for country in registry["countries"]}
        for name, url in url_for.items():
            country = by_name[name]
            page = pages.get(url) or {}
            if not page.get("ok"):
                continue
            plans, currency = amazon_plans(page.get("text") or "", country)
            if record_plans(catalog, amazon, country, plans, page.get("final_url") or url, currency or "", today, f"Official Amazon Prime page published this price on {today}."):
                added_countries += 1
        counts["amazonCountryPages"] = added_countries
        if added_countries:
            summary["sourcesWorked"].append("Amazon Prime official marketplace pages")
        log(f"Amazon Prime pages priced {added_countries} countries")

    # Google One locale pages. Amounts are rendered by script.
    goog = audits.get("goog1")
    supported = set(summary.get("googleOneSupported") or [])
    if goog and render_google_one and supported:
        rendered = 0
        added_countries = 0
        for country in registry["countries"]:
            if country["name"] not in supported or not unchecked(goog, country):
                continue
            iso = country["iso2"].lower()
            url = f"https://one.google.com/intl/en_{iso}/about/"
            html = chrome_dump(url)
            rendered += 1
            if not html:
                continue
            text = visible_text(html)
            if "google one" not in text.lower():
                continue
            plans, currency = google_one_plans(text, country)
            if record_plans(catalog, goog, country, plans, url, currency or "", today, f"Official Google One country page published this price on {today}."):
                added_countries += 1
            if rendered % 15 == 0:
                log(f"  Google One rendered {rendered}")
        counts["googleOneCountryPages"] = added_countries
        summary["googleOneRendered"] = rendered
        if added_countries:
            summary["sourcesWorked"].append("Google One official country pages")
        log(f"Google One country pages priced {added_countries} countries from {rendered} rendered pages")

    # Google Play listings: record a price only when one subscription amount and currency are clear.
    play_recorded = 0
    play_checked = 0
    play_rejected = 0
    for service_id, package in PLAY_LISTINGS.items():
        audit = audits.get(service_id)
        if not audit:
            continue
        for iso in ("US", "DE", "GB", "IN", "BR"):
            country = next(item for item in registry["countries"] if item["iso2"] == iso)
            url = f"https://play.google.com/store/apps/details?id={package}&hl=en&gl={iso}"
            html = chrome_dump(url) or ""
            play_checked += 1
            text = visible_text(html)
            ranges = re.findall(r"(?:€|£|\$|₹)\s*[0-9][0-9.,]*\s*-\s*(?:€|£|\$|₹)?\s*[0-9]", html)
            singles = []
            if not ranges:
                for _start, end, amount, token in iter_prices(text):
                    tail = text[end:end + 24].lower()
                    code = currency_from_token(token, country, text)
                    if code and re.search(r"month|subscription", tail):
                        singles.append((amount, code))
            if len(singles) == 1 and unchecked(audit, country):
                plan = {"tierId": "play", "tierName": "Google Play subscription", "amount": singles[0][0], "billing": "monthly"}
                play_recorded += record_plans(
                    catalog, audit, country, [plan], url, singles[0][1], today,
                    f"Official Google Play listing published this subscription price on {today}.",
                )
            else:
                play_rejected += 1
    summary["googlePlay"] = {"listingsChecked": play_checked, "pricesRecorded": play_recorded, "listingsWithoutClearSubscriptionPrice": play_rejected}
    log(f"Google Play listings checked {play_checked}, recorded {play_recorded}")


def run_discovery(catalog: dict, today: str) -> dict:
    seek = seek_candidates(load_page_fast, today, log)
    parsers = {
        "parse_spotify": lambda html: {},
        "extract_json_ld_offers": lambda html: [],
        "nearby_amount": lambda text, aliases: None,
        "money_amount": lambda text: None,
    }
    # Use the real parsers from the updater.
    from update_catalog import extract_embedded_offers, extract_json_ld_offers, money_amount, nearby_amount, parse_spotify
    parsers = {
        "parse_spotify": parse_spotify,
        "extract_json_ld_offers": lambda html: extract_json_ld_offers(html) + extract_embedded_offers(html),
        "nearby_amount": nearby_amount,
        "money_amount": money_amount,
    }
    discovered = discover_services(catalog, load_page, parsers, today, log)
    return {"seek": seek, "discovery": discovered}


def write_outputs(catalog: dict, summary: dict, discovery: dict) -> None:
    mark_existing_availability(catalog, TODAY)
    coverage = coverage_report(catalog)
    catalog["generatedAt"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    catalog["checkedAt"] = TODAY
    catalog["catalog"]["lastUpdated"] = TODAY
    catalog["coverage"] = {
        "countriesInRegistry": coverage["countriesInRegistry"],
        "unMembers": coverage["unMembers"],
        "unMembersWithAnyOfficialPrice": coverage["unMembersWithAnyOfficialPrice"],
        "distinctMarketsWithAnyOfficialPrice": coverage["distinctMarketsWithAnyOfficialPrice"],
        "serviceCountryPairs": coverage["serviceCountryPairs"],
    }
    catalog["countryExpansion"] = summary
    CATALOG_PATH.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")))
    COVERAGE_PATH.write_text(json.dumps(coverage, indent=2, ensure_ascii=False) + "\n")
    report = json.loads(REPORT_PATH.read_text()) if REPORT_PATH.exists() else {}
    report["coverage"] = {key: coverage[key] for key in coverage if key != "services"}
    report["generatedAt"] = catalog["generatedAt"]
    report["countrySources"] = summary
    report["discoveryThisPass"] = {
        "candidatesAdded": discovery.get("seek"),
        "servicesAdded": (discovery.get("discovery") or {}).get("servicesAdded") or [],
        "servicesSkipped": (discovery.get("discovery") or {}).get("servicesSkipped") or [],
    }
    # Keep the discovery section aligned with services that are actually in the catalog.
    catalog_ids = {audit.get("id") for audit in catalog.get("audits") or []}
    previous = report.get("discovery") or {}
    kept = []
    for item in previous.get("servicesAdded") or []:
        if isinstance(item, dict) and item.get("id") in catalog_ids:
            kept.append(item)
    for item in (discovery.get("discovery") or {}).get("servicesAdded") or []:
        if item.get("id") in catalog_ids and not any(existing.get("id") == item.get("id") for existing in kept):
            audit = next(audit for audit in catalog["audits"] if audit["id"] == item["id"])
            kept.append({
                "id": audit["id"],
                "name": audit.get("name"),
                "sourceUrl": (audit.get("sources") or [{}])[0].get("url"),
                "plans": [
                    {"name": price.get("tierName"), "amount": price.get("amount"), "currency": price.get("currency"), "billing": price.get("billing")}
                    for price in audit.get("prices") or []
                ],
                "checkedAt": audit.get("checkedAt"),
            })
    previous["servicesAdded"] = kept
    report["discovery"] = previous
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    summary["coverageAfter"] = coverage["serviceCountryPairs"]
    log(json.dumps(coverage["serviceCountryPairs"]))


def main() -> None:
    catalog = json.loads(CATALOG_PATH.read_text())
    before = coverage_report(catalog)["serviceCountryPairs"]
    summary = {
        "checkedAt": TODAY,
        "coverageBefore": before,
        "sourcesWorked": [],
        "worldwideUsd": "No official source in this pass said a service charges one price worldwide or prices every other country in USD.",
    }
    log(f"Coverage before: {before}")
    apply_availability_lists(catalog, TODAY, summary)
    expand_price_pages(catalog, TODAY, summary, render_google_one=True)
    discovery = run_discovery(catalog, TODAY)
    write_outputs(catalog, summary, discovery)
    log(json.dumps({key: summary[key] for key in summary if key != "googleOneSupported"}, indent=2))


if __name__ == "__main__":
    main()
