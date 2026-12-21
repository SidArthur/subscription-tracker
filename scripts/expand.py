#!/usr/bin/env python3
"""Discover official plans and expand country coverage without inventing prices."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
COUNTRIES_PATH = ROOT / "data" / "countries.json"
DISCOVERY_PATH = ROOT / "data" / "discovery.json"
WATCHLIST_PATH = ROOT / "data" / "watchlist.json"

SPOTIFY_TIER_NAMES = {
    "individual": "Individual",
    "standard": "Standard",
    "platinum": "Platinum",
    "duo": "Duo",
    "family": "Family",
    "student": "Student",
}

PLAN_STOPWORDS = {
    "free", "get started", "learn more", "sign up", "log in", "contact", "pricing",
    "monthly", "annual", "year", "month", "plan", "plans", "subscribe",
    "offer terms", "what plans does youtube tv offer",
}


def acceptable_plan_name(name: str) -> bool:
    lowered = re.sub(r"\s+", " ", name).strip().lower()
    if lowered in PLAN_STOPWORDS or "?" in name:
        return False
    if lowered.startswith(("what ", "more ", "your ", "see ")):
        return False
    if any(token in lowered for token in ("offer terms", "deserves", "prefer", "esperar")):
        return False
    return 3 <= len(name) <= 40


def load_json(path: Path, fallback):
    if not path.exists():
        return fallback
    return json.loads(path.read_text())


def country_registry() -> dict:
    return load_json(COUNTRIES_PATH, {"countries": []})


def country_index(registry: dict) -> dict[str, dict]:
    index = {}
    for country in registry.get("countries") or []:
        names = [country["name"], *(country.get("aliases") or [])]
        for name in names:
            index[name.strip().lower()] = country
    return index


def canonical_country(name: str, index: dict[str, dict]) -> dict | None:
    return index.get(str(name or "").strip().lower())


def slug_tier(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "", name.lower())
    return cleaned or "plan"


def official_host(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def same_brand(url: str, final_url: str) -> bool:
    left = official_host(url)
    right = official_host(final_url)
    if not left or not right:
        return False
    if left == right:
        return True
    left_brand = left.split(".")[-2] if "." in left else left
    right_brand = right.split(".")[-2] if "." in right else right
    return left_brand == right_brand


def extract_plan_prices(page: dict, parse_spotify, extract_json_ld_offers, nearby_amount, money_amount) -> list[dict]:
    """Return plan prices that an official page states clearly."""
    found = []
    seen = set()

    def remember(tier_id: str, tier_name: str, amount: float, billing: str = "monthly") -> None:
        if not tier_id or not tier_name or amount is None:
            return
        key = (tier_id, billing)
        if key in seen:
            return
        seen.add(key)
        found.append({
            "tierId": tier_id,
            "tierName": tier_name,
            "amount": amount,
            "billing": billing,
        })

    if page.get("spotify"):
        for tier_id, amount in page["spotify"].items():
            if tier_id == "studentstandard":
                tier_id = "student"
            remember(tier_id, SPOTIFY_TIER_NAMES.get(tier_id, tier_id.title()), amount)
        if found:
            return found

    for name, amount, currency in page.get("offers") or []:
        label = re.sub(r"\s+", " ", name).strip()
        if not acceptable_plan_name(label):
            continue
        remember(slug_tier(label), label, amount)

    html = page.get("html") or ""
    for match in re.finditer(r"<h[23][^>]*>\s*([^<]{2,40})\s*</h[23]>(.{0,500})", html, re.I | re.S):
        name = re.sub(r"\s+", " ", match.group(1)).strip()
        if not acceptable_plan_name(name):
            continue
        window = re.sub(r"<[^>]+>", " ", match.group(2))
        if re.search(r"\b(for the first|billed at|then autorenews|save \d+%)\b", window, re.I):
            continue
        amount = money_amount(window)
        if amount:
            remember(slug_tier(name), name, amount)
    return found[:8]


def blank_price(country: dict, plan: dict, source_url: str, today: str, service_id: str) -> dict:
    return {
        "country": country["name"],
        "tierId": plan["tierId"],
        "tierName": plan["tierName"],
        "amount": plan["amount"],
        "currency": country["currency"],
        "billing": plan.get("billing") or "monthly",
        "sourceUrl": source_url,
        "verifiedAt": today,
        "recheckedAt": today,
        "tax": "unknown",
        "channel": "web",
        "eligibility": "Regional eligibility must be confirmed; no cross-border purchase assumption.",
        "commitment": "Monthly renewal" if (plan.get("billing") or "monthly") == "monthly" else "Annual renewal",
        "equivalenceKey": f"{service_id}:{plan['tierId']}",
        "notes": f"Added from official source on {today}.",
        "availability": "public_offer_subject_to_eligibility",
        "excludeFromNewSubscriberRanking": False,
    }


def ensure_audit(catalog: dict, service: dict) -> dict:
    audit = next((item for item in catalog["audits"] if item.get("id") == service["id"]), None)
    if audit:
        return audit
    audit = {
        "id": service["id"],
        "name": service["name"],
        "category": service.get("category") or service.get("cat") or "Other",
        "emoji": service.get("emoji") or "◫",
        "auditStatus": "partial",
        "checkedAt": None,
        "sources": [{"url": service["sourceUrl"], "title": f"{service['name']} official pricing"}],
        "notes": "",
        "prices": [],
        "availability": {},
    }
    catalog["audits"].append(audit)
    return audit


def ensure_service(catalog: dict, service: dict) -> None:
    existing = next((item for item in catalog["catalog"]["services"] if item.get("id") == service["id"]), None)
    catalog.setdefault("sourceMeta", {})[service["id"]] = {
        "url": service["sourceUrl"],
        "label": f"{service['name']} pricing",
    }
    catalog.setdefault("brands", {}).setdefault(service["id"], {
        "color": "#5b52e8",
        "bg": "rgba(91,82,232,.10)",
        "emoji": service.get("emoji") or "◫",
    })
    if existing:
        return
    catalog["catalog"]["services"].append({
        "id": service["id"],
        "name": service["name"],
        "emoji": service.get("emoji") or "◫",
        "cat": service.get("category") or "Other",
        "tiers": [],
        "countries": [],
    })
    category = service.get("category") or "Other"
    if category not in catalog.get("catOrder", []):
        catalog.setdefault("catOrder", []).append(category)
        catalog.setdefault("catEmoji", {})[category] = service.get("emoji") or "◫"


def add_plan_to_service(catalog: dict, service_id: str, plan: dict) -> None:
    service = next((item for item in catalog["catalog"]["services"] if item.get("id") == service_id), None)
    if not service:
        return
    if not any(tier.get("id") == plan["tierId"] for tier in service.get("tiers") or []):
        service.setdefault("tiers", []).append({
            "id": plan["tierId"],
            "name": plan["tierName"],
            "billing": plan.get("billing") or "monthly",
        })


def page_currency(page: dict, fallback: str) -> str:
    html = page.get("html") or ""
    text = page.get("text") or ""
    match = re.search(r'"priceCurrency"\s*:\s*"([A-Z]{3})"', html)
    if match:
        return match.group(1)
    window = text[:8000]
    for symbol, code in (("R$", "BRL"), ("CA$", "CAD"), ("A$", "AUD"), ("NZ$", "NZD"), ("HK$", "HKD"), ("S$", "SGD"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR"), ("¥", "JPY"), ("₩", "KRW")):
        if symbol == "S$":
            if re.search(r"(?<!U)S\$", window):
                return code
            continue
        if symbol in window:
            return code
    if "US$" in window or "$" in window or "USD" in window:
        return "USD"
    return fallback or "USD"


def discover_services(catalog: dict, load_page, parsers: dict, today: str, log) -> dict:
    discovery = load_json(DISCOVERY_PATH, {"services": []})
    watchlist = load_json(WATCHLIST_PATH, {"services": []})
    candidates = []
    seen = {audit.get("id") for audit in catalog.get("audits") or []}
    seen.update(service.get("id") for service in catalog["catalog"]["services"])
    for source in (watchlist.get("services") or []) + (discovery.get("services") or []):
        service_id = source.get("id")
        url = source.get("sourceUrl")
        if not service_id or not url or service_id in seen:
            continue
        seen.add(service_id)
        candidates.append(source)

    summary = {"candidatesChecked": 0, "servicesAdded": [], "servicesSkipped": []}
    if not candidates:
        return summary

    log(f"Checking {len(candidates)} candidate services from official pricing pages")
    pages = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(load_page, item["sourceUrl"]): item for item in candidates}
        for future in as_completed(futures):
            item = futures[future]
            pages[item["id"]] = future.result()

    us = next(country for country in country_registry()["countries"] if country["iso2"] == "US")
    for item in candidates:
        summary["candidatesChecked"] += 1
        page = pages.get(item["id"]) or {}
        url = item["sourceUrl"]
        if not page.get("ok") or not same_brand(url, page.get("final_url") or url):
            summary["servicesSkipped"].append({"id": item["id"], "reason": "official page unreadable"})
            continue
        plans = extract_plan_prices(page, **parsers)
        if not plans:
            summary["servicesSkipped"].append({"id": item["id"], "reason": "no unambiguous official plan price"})
            continue
        currency = page_currency(page, "USD")
        country = dict(us)
        country["currency"] = currency
        ensure_service(catalog, item)
        audit = ensure_audit(catalog, item)
        audit["name"] = item["name"]
        audit["sources"] = [{"url": url, "title": f"{item['name']} official pricing"}]
        audit["checkedAt"] = today
        for plan in plans:
            add_plan_to_service(catalog, item["id"], plan)
            price = blank_price(country, plan, page.get("final_url") or url, today, item["id"])
            price["currency"] = currency
            audit.setdefault("prices", []).append(price)
        audit["notes"] = f"Added automatically on {today} from the official pricing page. Only the published market on that page was recorded."
        summary["servicesAdded"].append({
            "id": item["id"],
            "name": item["name"],
            "sourceUrl": url,
            "plans": [plan["tierName"] for plan in plans],
            "checkedAt": today,
        })
        log(f"  added {item['name']} with {len(plans)} official plan(s)")
    return summary


def discover_tiers(catalog: dict, pages: dict, parsers: dict, today: str, log) -> dict:
    added = []
    index = country_index(country_registry())
    for audit in catalog.get("audits") or []:
        known = {(price.get("country"), price.get("tierId")) for price in audit.get("prices") or []}
        known_tiers = {price.get("tierId") for price in audit.get("prices") or []}
        sources = []
        for source in audit.get("sources") or []:
            if source.get("url"):
                sources.append(source["url"])
        for price in audit.get("prices") or []:
            if price.get("sourceUrl"):
                sources.append(price["sourceUrl"])
        for url in dict.fromkeys(sources):
            page = pages.get(url)
            if not page or not page.get("ok"):
                continue
            plans = extract_plan_prices(page, **parsers)
            # New tiers are added only from structured offers or a dedicated plan parser.
            if not page.get("spotify") and not page.get("offers"):
                continue
            if not plans:
                continue
            # Attach a newly published plan only to markets that already have a verified price from this source.
            markets = [price for price in audit.get("prices") or [] if price.get("sourceUrl") == url]
            countries = {price.get("country") for price in markets}
            currency_by_country = {price.get("country"): price.get("currency") for price in markets}
            for country_name in countries:
                country = canonical_country(country_name, index)
                if not country:
                    continue
                for plan in plans:
                    if plan["tierId"] in known_tiers and (country_name, plan["tierId"]) in known:
                        continue
                    if (country_name, plan["tierId"]) in known:
                        continue
                    # Only add a tier that is new to this service, not a renamed existing plan.
                    if plan["tierId"] in known_tiers:
                        continue
                    record = blank_price(country, plan, url, today, audit["id"])
                    record["currency"] = currency_by_country.get(country_name) or record["currency"]
                    audit.setdefault("prices", []).append(record)
                    add_plan_to_service(catalog, audit["id"], plan)
                    known.add((country_name, plan["tierId"]))
                    known_tiers.add(plan["tierId"])
                    added.append({
                        "service": audit["id"],
                        "country": country_name,
                        "tier": plan["tierId"],
                        "amount": plan["amount"],
                        "sourceUrl": url,
                    })
    if added:
        log(f"Added {len(added)} new official tier prices")
    return {"tiersAdded": added}


def spotify_urls(country: dict) -> list[str]:
    locale = country.get("spotifyLocale") or country["iso2"].lower()
    urls = [
        f"https://www.spotify.com/{locale}/premium/",
        f"https://www.spotify.com/{locale}-en/premium/",
    ]
    if country["iso2"] == "GB":
        urls.insert(0, "https://www.spotify.com/uk/premium/")
    return list(dict.fromkeys(urls))


def spotify_page_status(page: dict, country: dict) -> str:
    if not page.get("ok"):
        return "unchecked"
    final = (page.get("final_url") or page.get("url") or "").lower()
    title_html = (page.get("html") or "")[:4000].lower()
    if "page not found" in title_html or "/us/" + (country.get("spotifyLocale") or "") + "/premium" in final:
        return "unavailable"
    locale = (country.get("spotifyLocale") or country["iso2"].lower()).lower()
    if f"/{locale}/" not in final and f"/{locale}-" not in final and not (country["iso2"] == "GB" and "/uk/" in final):
        return "unchecked"
    if page.get("spotify"):
        return "priced"
    return "unchecked"


def expand_spotify(catalog: dict, load_page, today: str, log) -> dict:
    audit = next((item for item in catalog["audits"] if item.get("id") == "spotify"), None)
    if not audit:
        return {"spotifyChecked": 0, "spotifyAdded": 0, "spotifyUnavailable": 0}
    registry = country_registry()
    index = country_index(registry)
    priced_countries = {canonical_country(price.get("country"), index)["name"] for price in audit.get("prices") or [] if canonical_country(price.get("country"), index)}
    availability = audit.setdefault("availability", {})
    todo = []
    for country in registry["countries"]:
        if country["name"] in priced_countries:
            availability[country["name"]] = {
                "status": "available",
                "checkedAt": today,
                "sourceUrl": next((price.get("sourceUrl") for price in audit["prices"] if canonical_country(price.get("country"), index) and canonical_country(price.get("country"), index)["name"] == country["name"]), "https://www.spotify.com/premium/"),
            }
            continue
        current = availability.get(country["name"]) or {}
        if current.get("status") in {"unavailable", "available"} and current.get("checkedAt") == today:
            continue
        todo.append(country)

    log(f"Checking Spotify official country pages for {len(todo)} markets")
    pages = {}
    urls = []
    for country in todo:
        urls.extend(spotify_urls(country))
    unique_urls = list(dict.fromkeys(urls))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(load_page, url): url for url in unique_urls}
        done = 0
        for future in as_completed(futures):
            url = futures[future]
            pages[url] = future.result()
            done += 1
            if done % 40 == 0 or done == len(unique_urls):
                log(f"  Spotify pages {done}/{len(unique_urls)}")

    added = 0
    unavailable = 0
    for country in todo:
        status = "unchecked"
        chosen = None
        unavailable_page = None
        for url in spotify_urls(country):
            page = pages.get(url) or {}
            candidate = spotify_page_status(page, country)
            if candidate == "priced":
                status = "priced"
                chosen = page
                break
            if candidate == "unavailable" and unavailable_page is None:
                unavailable_page = page
        if status != "priced" and unavailable_page is not None:
            status = "unavailable"
            chosen = unavailable_page
        if status == "priced" and chosen:
            source = chosen.get("final_url") or chosen.get("url")
            for tier_id, amount in chosen["spotify"].items():
                if tier_id == "studentstandard":
                    tier_id = "student"
                if tier_id == "standard" and chosen["spotify"].get("individual") == amount:
                    continue
                if tier_id not in SPOTIFY_TIER_NAMES:
                    continue
                plan = {"tierId": tier_id, "tierName": SPOTIFY_TIER_NAMES[tier_id], "amount": amount, "billing": "monthly"}
                # Keep the market currency already used by Spotify pages when the parser found a local amount.
                record = blank_price(country, plan, source, today, "spotify")
                # Prefer a currency code printed on the page when present.
                record["currency"] = page_currency(chosen, country["currency"])
                audit.setdefault("prices", []).append(record)
                add_plan_to_service(catalog, "spotify", plan)
                added += 1
            availability[country["name"]] = {"status": "available", "checkedAt": today, "sourceUrl": source}
            priced_countries.add(country["name"])
        elif status == "unavailable":
            availability[country["name"]] = {
                "status": "unavailable",
                "checkedAt": today,
                "sourceUrl": (chosen or {}).get("final_url") or spotify_urls(country)[0],
                "reason": "Official Spotify country page is not published for this market.",
            }
            unavailable += 1
        else:
            availability.setdefault(country["name"], {"status": "unchecked"})
    return {"spotifyChecked": len(todo), "spotifyAdded": added, "spotifyUnavailable": unavailable}


def mark_existing_availability(catalog: dict, today: str) -> None:
    registry = country_registry()
    index = country_index(registry)
    for audit in catalog.get("audits") or []:
        availability = audit.setdefault("availability", {})
        priced = set()
        source_by_country = {}
        checked_by_country = {}
        for price in audit.get("prices") or []:
            country = canonical_country(price.get("country"), index)
            name = country["name"] if country else price.get("country")
            if not name:
                continue
            priced.add(name)
            source_by_country[name] = price.get("sourceUrl")
            checked_by_country[name] = price.get("recheckedAt") or price.get("verifiedAt") or today
        for name in priced:
            availability[name] = {
                "status": "available",
                "checkedAt": checked_by_country.get(name) or today,
                "sourceUrl": source_by_country.get(name),
            }
        for country in registry["countries"]:
            availability.setdefault(country["name"], {"status": "unchecked"})


def apply_data_fixes(catalog: dict) -> list[str]:
    fixes = []
    for audit in catalog.get("audits") or []:
        if audit.get("id") == "grok" and audit.get("name") != "Grok":
            audit["name"] = "Grok"
            fixes.append("Renamed Grok")
        if audit.get("id") == "cursor":
            if audit.get("name") != "Cursor":
                audit["name"] = "Cursor"
                fixes.append("Renamed Cursor")
            sources = []
            for source in audit.get("sources") or []:
                url = source.get("url") or ""
                if "cursor.com/pricing" in url:
                    continue
                sources.append(source)
            if sources != (audit.get("sources") or []):
                audit["sources"] = sources
                fixes.append("Removed cursor.com/pricing from the Cursor audit sources")
            for price in audit.get("prices") or []:
                if "cursor.com/pricing" in (price.get("sourceUrl") or ""):
                    price["sourceUrl"] = "https://grok.com/pricing"
                    price["notes"] = ((price.get("notes") or "") + " Source corrected to the official plan page.").strip()
                    fixes.append("Corrected a Cursor price source URL")
        if audit.get("id") == "deliverooplus":
            for price in audit.get("prices") or []:
                if price.get("tierId") == "goldmonthly" or price.get("tierName") == "goldmonthly":
                    price["tierId"] = "gold"
                    price["tierName"] = "Plus Gold"
                    fixes.append("Renamed Deliveroo Plus Gold")
        if audit.get("id") == "spotify":
            merged = []
            seen = set()
            for price in audit.get("prices") or []:
                if price.get("tierId") == "studentstandard":
                    price["tierId"] = "student"
                    price["tierName"] = "Student"
                key = (price.get("country"), price.get("tierId"), price.get("currency"))
                if key in seen:
                    continue
                seen.add(key)
                merged.append(price)
            if len(merged) != len(audit.get("prices") or []):
                fixes.append("Merged duplicate Spotify Student rows")
            audit["prices"] = merged
        if audit.get("id") == "grok":
            audit["sources"] = [source for source in audit.get("sources") or [] if "cursor.com/pricing" not in (source.get("url") or "")]

    for service in catalog["catalog"]["services"]:
        if service.get("id") == "grok":
            service["name"] = "Grok"
        if service.get("id") == "cursor":
            service["name"] = "Cursor"
        if service.get("id") == "deliverooplus":
            for tier in service.get("tiers") or []:
                if tier.get("id") == "goldmonthly" or tier.get("name") == "goldmonthly":
                    tier["id"] = "gold"
                    tier["name"] = "Plus Gold"
        if service.get("id") == "spotify":
            service["tiers"] = [tier for tier in service.get("tiers") or [] if tier.get("id") != "studentstandard"]
            if not any(tier.get("id") == "student" for tier in service["tiers"]):
                service["tiers"].append({"id": "student", "name": "Student", "billing": "monthly"})
    return list(dict.fromkeys(fixes))


def coverage_report(catalog: dict) -> dict:
    registry = country_registry()
    index = country_index(registry)
    countries = registry["countries"]
    un_names = {country["name"] for country in countries if country.get("unMember")}
    catalog_countries = set()
    services = []
    priced_pairs = unavailable_pairs = unchecked_pairs = 0
    for audit in catalog.get("audits") or []:
        availability = audit.get("availability") or {}
        priced = unavailable = unchecked = 0
        for country in countries:
            status = (availability.get(country["name"]) or {}).get("status") or "unchecked"
            if status == "available":
                priced += 1
                priced_pairs += 1
                catalog_countries.add(country["name"])
            elif status == "unavailable":
                unavailable += 1
                unavailable_pairs += 1
            else:
                unchecked += 1
                unchecked_pairs += 1
        services.append({
            "id": audit.get("id"),
            "name": audit.get("name"),
            "pricedCountries": priced,
            "unavailableCountries": unavailable,
            "uncheckedCountries": unchecked,
        })
    un_covered = len(catalog_countries & un_names)
    return {
        "countriesInRegistry": len(countries),
        "unMembers": 193,
        "unMembersWithAnyOfficialPrice": un_covered,
        "territoriesInRegistry": len(countries) - 193,
        "distinctMarketsWithAnyOfficialPrice": len(catalog_countries),
        "serviceCountryPairs": {
            "priced": priced_pairs,
            "unavailable": unavailable_pairs,
            "unchecked": unchecked_pairs,
            "total": priced_pairs + unavailable_pairs + unchecked_pairs,
        },
        "services": services,
    }
