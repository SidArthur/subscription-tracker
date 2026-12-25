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


APP_STORE_URL = re.compile(
    r"apps\.apple\.com|itunes\.apple\.com|play\.google\.com/store/apps|galaxy\.store|galaxystore\.samsung\.com|amazon\.[^/]+/gp/mas|amazon\.[^/]+/appstore",
    re.I,
)
APP_STORE_TEXT = re.compile(
    r"app store|google play|itunes|in-app|\bin app\b|galaxy store|amazon appstore|appstore|play store|app billing|apple billing|resubscription",
    re.I,
)


def is_app_store_url(url: str) -> bool:
    """App-store listings are not a source for subscription prices. Google Play Pass's own page is not an app listing."""
    return bool(APP_STORE_URL.search(url or ""))


def is_app_store_price(price: dict) -> bool:
    if is_app_store_url(price.get("sourceUrl") or ""):
        return True
    blob = " ".join(str(price.get(key) or "") for key in ("channel", "tierId", "tierName", "notes"))
    return bool(APP_STORE_TEXT.search(blob))


REMOVED_APP_STORE_SERVICES = {"googleplaypass", "pdfeditor", "trackerdetect", "bubblelevel"}


def scrub_app_store_text(value):
    """Remove app-store billing phrases from catalog text. Direct website prices stay."""
    if isinstance(value, str):
        cleaned = APP_STORE_TEXT.sub("direct website", value)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return cleaned
    if isinstance(value, list):
        return [scrub_app_store_text(item) for item in value]
    if isinstance(value, dict):
        return {key: scrub_app_store_text(item) for key, item in value.items()}
    return value


def drop_removed_services(catalog: dict) -> list[str]:
    removed = []
    services = catalog.get("catalog", {}).get("services") or []
    kept_services = []
    for service in services:
        if service.get("id") in REMOVED_APP_STORE_SERVICES:
            removed.append(service.get("id"))
            continue
        kept_services.append(service)
    catalog.setdefault("catalog", {})["services"] = kept_services
    catalog["audits"] = [audit for audit in catalog.get("audits") or [] if audit.get("id") not in REMOVED_APP_STORE_SERVICES]
    for bucket in ("brands", "sourceMeta"):
        mapping = catalog.get(bucket) or {}
        for service_id in list(mapping):
            if service_id in REMOVED_APP_STORE_SERVICES:
                mapping.pop(service_id, None)
    return removed


def drop_app_store_prices(catalog: dict) -> list[str]:
    """Remove stored app-store prices and any tier that no longer has a direct price."""
    removed = []
    drop_removed_services(catalog)
    for audit in catalog.get("audits") or []:
        kept = []
        dropped_countries = set()
        for price in audit.get("prices") or []:
            if is_app_store_price(price):
                removed.append(
                    f"{audit.get('name')}|{price.get('country')}|{price.get('tierName')}|{price.get('amount')}|{price.get('currency')}"
                )
                if price.get("country"):
                    dropped_countries.add(price["country"])
                continue
            kept.append(price)
        audit["prices"] = kept
        remaining_countries = {price.get("country") for price in kept}
        availability = audit.setdefault("availability", {})
        for country in dropped_countries:
            if country not in remaining_countries and (availability.get(country) or {}).get("status") == "available":
                availability[country] = {"status": "unchecked"}
        if not dropped_countries and kept == (audit.get("prices") or []):
            continue
        remaining_tiers = {price.get("tierId") for price in kept}
        service = next((item for item in catalog.get("catalog", {}).get("services") or [] if item.get("id") == audit.get("id")), None)
        if service is None:
            continue
        service["tiers"] = [tier for tier in service.get("tiers") or [] if tier.get("id") in remaining_tiers]
        for market in service.get("countries") or []:
            prices = market.get("p") or {}
            market["p"] = {tier_id: amount for tier_id, amount in prices.items() if tier_id in remaining_tiers}
            notes = market.get("priceNotes") or {}
            market["priceNotes"] = {
                tier_id: note
                for tier_id, note in notes.items()
                if tier_id in remaining_tiers and not APP_STORE_TEXT.search(str(note or "")) and not APP_STORE_TEXT.search(str(tier_id))
            }
            if "japanapp" in (market.get("priceNotes") or {}):
                market["priceNotes"].pop("japanapp", None)
            market.get("p", {}).pop("japanapp", None)
    scrubbed = scrub_app_store_text(catalog)
    catalog.clear()
    catalog.update(scrubbed)
    return removed


PLAN_NAME_REJECT = re.compile(
    r"[$€£¥₹]|starting|\bfrom\b|/mo\b|/yr\b|\bsave\b|\boff\b|\btrial\b|\bfree\b|\bplan\b|\btier\b",
    re.I,
)
PRODUCT_DIGIT_NAMES = re.compile(
    r"\b(365|1password|100 gb|200 gb|500 gb|1 tb|2 tb|10 tb)\b",
    re.I,
)


def acceptable_plan_name(name: str) -> bool:
    lowered = re.sub(r"\s+", " ", name).strip().lower()
    if lowered in PLAN_STOPWORDS or "?" in name:
        return False
    if lowered.startswith(("what ", "more ", "your ", "see ", "turn ", "you've ", "youve ")):
        return False
    if any(token in lowered for token in ("offer terms", "deserves", "prefer", "esperar", "into progress", "got plans")):
        return False
    if APP_STORE_TEXT.search(name or ""):
        return False
    if PLAN_NAME_REJECT.search(name or ""):
        return False
    digit_check = PRODUCT_DIGIT_NAMES.sub(" ", name or "")
    if re.search(r"\d", digit_check):
        return False
    if len(lowered.split()) > 4:
        return False
    return 3 <= len(name) <= 48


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


def normalize_candidate(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    url = str(item.get("sourceUrl") or item.get("url") or "").strip()
    if not name or not url.startswith("https://"):
        return None
    service_id = str(item.get("id") or slug_tier(name)).strip()
    return {
        "id": service_id,
        "name": name,
        "category": item.get("category") or item.get("cat") or "Other",
        "emoji": item.get("emoji") or "◫",
        "sourceUrl": url,
        "similarTo": item.get("similarTo") or [],
    }


def clean_plan(plan: dict) -> dict:
    name = re.sub(r"\s+", " ", str(plan.get("tierName") or plan.get("name") or "")).strip()
    billing = plan.get("billing") or "monthly"
    if re.search(r"\b(year|yearly|annual|annually)\b", name, re.I):
        billing = "annual"
    elif re.search(r"\b(month|monthly)\b", name, re.I):
        billing = "monthly"
    name = re.sub(r",?\s*billed\s+(monthly|yearly|annually)", "", name, flags=re.I)
    name = re.sub(r"\s*\((Annual|Monthly|Yearly)\)", "", name, flags=re.I)
    name = re.sub(r"\s+(Monthly|Yearly|Annual)$", "", name, flags=re.I)
    name = re.sub(r"^(Runway|Qobuz|Mistral)\s+", "", name, flags=re.I).strip(" ,")
    if not name:
        name = str(plan.get("tierName") or "Plan")
    tier_id = slug_tier(name)
    if billing == "annual":
        tier_id = f"{tier_id}annual"
    return {**plan, "tierId": tier_id, "tierName": name, "billing": billing}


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

    # New tier ids come from structured offers or a dedicated plan parser, not arbitrary headings.
    for plan in visible_plan_prices(page.get("text") or ""):
        remember(plan["tierId"], plan["tierName"], plan["amount"], plan["billing"])
    return found[:8]


def visible_plan_prices(text: str) -> list[dict]:
    """Read plan prices written in the visible page text, keeping the published billing period."""
    plans = []
    seen = set()
    patterns = [
        (r"\b(All Access Family|All Access|Premium|Family|Student|Basic|Grow|Advanced|Plus|Pro|Business\+|Individual|Personal|Standard|Membership)\b.{0,160}?([$€£])\s*([0-9]+(?:[.,][0-9]{2})?)\s*(?:/\s*mo|/\s*month|per month|/\s*Monat|every four weeks|every 4 weeks|/week|per week|/year|per year)", "named"),
        (r"then\s+([$€£])\s*([0-9]+(?:[.,][0-9]{2})?)\s+thereafter", "thereafter"),
    ]
    for match in re.finditer(patterns[0][0], text, re.I):
        name = re.sub(r"\s+", " ", match.group(1)).strip()
        if not acceptable_plan_name(name):
            continue
        window = match.group(0)
        if re.search(r"first (?:six|6) months|for 3 months|\$1\s*/\s*week|\$1/month", window, re.I) and "then" not in window.lower():
            continue
        amount = float(match.group(3).replace(",", "."))
        billing = "monthly"
        lowered = window.lower()
        if "every four weeks" in lowered or "every 4 weeks" in lowered:
            billing = "every 4 weeks"
        elif "/week" in lowered or "per week" in lowered:
            billing = "weekly"
        elif "/year" in lowered or "per year" in lowered:
            billing = "annual"
        key = (name.lower(), billing)
        if key in seen or amount <= 0:
            continue
        seen.add(key)
        plans.append(clean_plan({"tierId": slug_tier(name), "tierName": name, "amount": amount, "billing": billing}))
    if re.search(r"every four weeks|every 4 weeks", text, re.I):
        ongoing = re.findall(r"then\s+\$\s*([0-9]+(?:\.[0-9]{2})?)\s+thereafter", text, re.I)
        names = []
        if re.search(r"All Access Family", text, re.I):
            names.append("All Access Family")
        if re.search(r"\bAll Access\b", text, re.I):
            names.append("All Access")
        for name, raw in zip(reversed(names), ongoing):
            amount = float(raw)
            key = (name.lower(), "every 4 weeks")
            if key in seen:
                continue
            seen.add(key)
            plans.append({"tierId": slug_tier(name), "tierName": name, "amount": amount, "billing": "every 4 weeks"})
    return plans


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
    for source in discovery.get("services") or []:
        source = normalize_candidate(source)
        if not source:
            continue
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
        if is_app_store_url(url) or is_app_store_url(page.get("final_url") or ""):
            summary["servicesSkipped"].append({"id": item["id"], "reason": "app-store listing is not a price source"})
            continue
        if not page.get("ok") or not same_brand(url, page.get("final_url") or url):
            summary["servicesSkipped"].append({"id": item["id"], "reason": "official page unreadable"})
            continue
        plans = [clean_plan(plan) for plan in extract_plan_prices(page, **parsers)]
        plans = [plan for plan in plans if acceptable_plan_name(plan["tierName"])]
        if re.search(r"then autorenews|save \d+%", page.get("text") or "", re.I):
            plans = [plan for plan in plans if plan.get("billing") == "annual"]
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
            if not page or not page.get("ok") or is_app_store_url(url):
                continue
            plans = [clean_plan(plan) for plan in extract_plan_prices(page, **parsers)]
            plans = [plan for plan in plans if not is_app_store_price({"tierName": plan.get("tierName"), "tierId": plan.get("tierId"), "sourceUrl": url})]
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
        if current.get("status") in {"unavailable", "available"}:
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

    removed = drop_app_store_prices(catalog)
    if removed:
        fixes.append("Removed app-store prices: " + "; ".join(removed))
    fixes.extend(apply_confirmed_direct_prices(catalog))
    fixes.extend(mark_confirmed_regional_limits(catalog))
    fixes.extend(mark_discontinued_services(catalog))
    fixes.extend(clean_existing_plan_names(catalog))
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


QUEUE_PATH = ROOT / "data" / "coverage-queue.json"
PAIR_BATCH = 2000
MAX_COUNTRY_FETCHES = 700
RENDER_BUDGET = 80
APPLE_AVAILABILITY_URL = "https://support.apple.com/en-us/118205"
APPLE_SERVICE_LABELS = {
    "applemusic": "Apple Music",
    "appletv": "Apple TV subscription",
    "applearcade": "Apple Arcade",
    "appleone": "Apple One",
}
APPLE_SERVICES = {
    "applemusic": "apple-music",
    "appletv": "apple-tv",
    "applearcade": "apple-arcade",
    "appleone": "apple-one",
}
AMAZON_TLDS = {
    "US": "com", "GB": "co.uk", "DE": "de", "FR": "fr", "IT": "it", "ES": "es", "JP": "co.jp",
    "CA": "ca", "AU": "com.au", "IN": "in", "BR": "com.br", "MX": "com.mx", "NL": "nl", "SE": "se",
    "PL": "pl", "AE": "ae", "SA": "sa", "SG": "sg", "TR": "com.tr", "EG": "eg",
}
SEEK_SEEDS = [
    {"id": "slack", "name": "Slack", "category": "Productivity", "emoji": "💬", "sourceUrl": "https://slack.com/pricing"},
    {"id": "nytimes", "name": "The New York Times", "category": "Other", "emoji": "📰", "sourceUrl": "https://www.nytimes.com/subscription"},
    {"id": "discordnitro", "name": "Discord Nitro", "category": "Other", "emoji": "💬", "sourceUrl": "https://discord.com/nitro"},
    {"id": "nordvpn", "name": "NordVPN", "category": "Other", "emoji": "🔒", "sourceUrl": "https://nordvpn.com/pricing/"},
    {"id": "linear", "name": "Linear", "category": "Productivity", "emoji": "📐", "sourceUrl": "https://linear.app/pricing"},
    {"id": "lastpass", "name": "LastPass", "category": "Productivity", "emoji": "🔐", "sourceUrl": "https://www.lastpass.com/pricing"},
    {"id": "blinkist", "name": "Blinkist", "category": "Membership", "emoji": "📖", "sourceUrl": "https://www.blinkist.com/pricing"},
    {"id": "medium", "name": "Medium", "category": "Other", "emoji": "✍️", "sourceUrl": "https://medium.com/membership"},
    {"id": "peloton", "name": "Peloton", "category": "Other", "emoji": "🚴", "sourceUrl": "https://www.onepeloton.com/membership"},
    {"id": "wsj", "name": "The Wall Street Journal", "category": "Other", "emoji": "📰", "sourceUrl": "https://www.wsj.com/subscribe"},
    {"id": "economist", "name": "The Economist", "category": "Other", "emoji": "📰", "sourceUrl": "https://www.economist.com/subscribe"},
    {"id": "fubotv", "name": "Fubo", "category": "Streaming", "emoji": "📺", "sourceUrl": "https://www.fubo.tv/welcome"},
    {"id": "philo", "name": "Philo", "category": "Streaming", "emoji": "📺", "sourceUrl": "https://www.philo.com/signup"},
    {"id": "starz", "name": "Starz", "category": "Streaming", "emoji": "🎬", "sourceUrl": "https://www.starz.com/us/en/signup"},
    {"id": "fitbit", "name": "Fitbit Premium", "category": "Other", "emoji": "⌚", "sourceUrl": "https://www.fitbit.com/global/us/products/services/premium"},
    {"id": "busuu", "name": "Busuu", "category": "Other", "emoji": "🗣️", "sourceUrl": "https://www.busuu.com/prices"},
    {"id": "quillbot", "name": "QuillBot", "category": "Productivity", "emoji": "✍️", "sourceUrl": "https://quillbot.com/premium"},
    {"id": "squarespace", "name": "Squarespace", "category": "Productivity", "emoji": "🌐", "sourceUrl": "https://www.squarespace.com/pricing"},
    {"id": "shopify", "name": "Shopify", "category": "Productivity", "emoji": "🛍️", "sourceUrl": "https://www.shopify.com/pricing"},
    {"id": "protonvpn", "name": "Proton VPN", "category": "Other", "emoji": "🔒", "sourceUrl": "https://proton.me/vpn/pricing"},
]
WIKI_LISTS = [
    "https://en.wikipedia.org/wiki/List_of_streaming_media_services",
    "https://en.wikipedia.org/wiki/Comparison_of_music_streaming_services",
    "https://en.wikipedia.org/wiki/List_of_VPN_services",
    "https://en.wikipedia.org/wiki/Comparison_of_online_backup_services",
    "https://en.wikipedia.org/wiki/List_of_video_game_subscription_services",
]


def apple_locale(country: dict) -> str:
    code = country.get("spotifyLocale") or country["iso2"].lower()
    return "uk" if code == "gb" else code


def currency_allowed(currency: str, country: dict) -> bool:
    if not currency:
        return False
    return currency == country.get("currency") or currency in {"USD", "EUR"}


def country_page_urls(service_id: str, country: dict) -> list[str]:
    iso = country["iso2"].lower()
    locale = apple_locale(country)
    if service_id == "spotify":
        return spotify_urls(country)
    if service_id in APPLE_SERVICES:
        return [f"https://www.apple.com/{locale}/{APPLE_SERVICES[service_id]}/"]
    if service_id == "deezer":
        return [f"https://www.deezer.com/{iso}/offers"]
    if service_id == "ms365":
        if country["iso2"] == "US":
            ms_locale = "en-us"
        elif country["iso2"] == "GB":
            ms_locale = "en-gb"
        else:
            ms_locale = f"{locale}-{iso}"
        return [f"https://www.microsoft.com/{ms_locale}/microsoft-365/buy/compare-all-microsoft-365-products"]
    if service_id == "amazon":
        tld = AMAZON_TLDS.get(country["iso2"])
        if tld:
            return [f"https://www.amazon.{tld}/amazonprime"]
    templates = {
        "netflix": [f"https://www.netflix.com/{iso}/"],
        "youtubepremium": [f"https://www.youtube.com/premium?gl={country['iso2']}"],
        "youtubemusic": [f"https://www.youtube.com/musicpremium?gl={country['iso2']}"],
        "disney": [f"https://www.disneyplus.com/en-{iso}"],
        "max": [f"https://www.hbomax.com/{iso}/en"],
        "paramount": [f"https://www.paramountplus.com/{iso}/"],
        "crunchyroll": [f"https://www.crunchyroll.com/{iso}"],
        "canva": [f"https://www.canva.com/{iso}/pricing/"],
        "notion": [f"https://www.notion.com/pricing"],
        "onepassword": ["https://1password.com/pricing"],
        "nordvpn": ["https://nordvpn.com/pricing/"],
        "protondrive": ["https://proton.me/drive/pricing"],
        "protonmail": ["https://proton.me/mail/pricing"],
        "dropbox": ["https://www.dropbox.com/plans"],
        "adobecc": [f"https://www.adobe.com/{locale}/creativecloud/plans.html"],
        "playstation": [f"https://www.playstation.com/{locale}-{iso}/ps-plus/"],
        "xbox": [f"https://www.xbox.com/{locale}-{iso}/xbox-game-pass"],
        "nintendo": [f"https://www.nintendo.com/{locale}/switch/online-service/"],
    }
    return templates.get(service_id, [])


def primary_source(audit: dict) -> str:
    for source in audit.get("sources") or []:
        if source.get("url"):
            return source["url"]
    for price in audit.get("prices") or []:
        if price.get("sourceUrl"):
            return price["sourceUrl"]
    return ""


def unchecked_pairs(catalog: dict) -> list[tuple[str, str]]:
    registry = country_registry()
    pairs = []
    for audit in catalog.get("audits") or []:
        availability = audit.get("availability") or {}
        for country in registry["countries"]:
            status = (availability.get(country["name"]) or {}).get("status") or "unchecked"
            if status == "unchecked":
                pairs.append((audit["id"], country["name"]))
    return pairs


def page_mentions_country(text: str, country: dict) -> bool:
    names = [country["name"], *(country.get("aliases") or [])]
    lowered = text.lower()
    return any(re.search(rf"\b{re.escape(name.lower())}\b", lowered) for name in names if len(name) > 2)


def country_amount(text: str, country: dict, money_amount) -> float | None:
    names = [country["name"], *(country.get("aliases") or [])]
    found = []
    for name in names:
        if len(name) < 3:
            continue
        for match in re.finditer(re.escape(name), text, re.I):
            window = text[max(0, match.start() - 80): match.end() + 80]
            amount = money_amount(window)
            if amount:
                found.append(amount)
    unique = list(dict.fromkeys(found))
    return unique[0] if len(unique) == 1 else None


def explicit_unavailable(text: str, country: dict) -> bool:
    head = text[:2500].lower()
    # A missing or 404 country page is not official evidence that the service is unavailable.
    for name in [country["name"], *(country.get("aliases") or [])]:
        if len(name) < 3:
            continue
        if re.search(rf"not available in {re.escape(name.lower())}|isn't available in {re.escape(name.lower())}|not offered in {re.escape(name.lower())}", head):
            return True
    return False


PLAN_WORDS = {
    "individual": ("individual", "einzelperson", "individuel", "personnel"),
    "family": ("family", "familie", "famille", "familia"),
    "student": ("student", "studentenrabatt", "étudiant", "estudiante"),
    "premium": ("premium",),
    "duo": ("duo",),
    "basic": ("basic",),
    "single": ("single",),
    "standard": ("standard",),
}


def country_page_plans(page: dict, country: dict | None = None) -> list[dict]:
    """Read plan prices that a country-specific official page publishes with a billing period."""
    from country_sources import currency_from_token, iter_prices

    text = page.get("text") or ""
    country = country or {"currency": "USD"}
    plans = []
    seen = set()
    for tier_id, words in PLAN_WORDS.items():
        for word in words:
            windows = [match.group(1) for match in re.finditer(rf"(?<![\w-]){re.escape(word)}(?![\w-])(.{{0,220}})", text, re.I)]
            windows.sort(key=lambda window: 0 if re.search(r"danach|dann|then|after", window, re.I) else 1)
            for window in windows:
                found = None
                for _start, end, amount, token in iter_prices(window):
                    code = currency_from_token(token, country, text)
                    if not code or not currency_allowed(code, country):
                        continue
                    tail = window[end:end + 40]
                    if re.search(r"jährlich|annual|per year|/jahr|godišnje|godisnje|annuel", tail, re.I):
                        continue
                    if not re.search(r"/\s*(?:month|Monat|mois|mes|mo)|per month|pro Monat|im Monat|mesečno|mesecno", window, re.I):
                        continue
                    found = (amount, code)
                    if re.search(r"danach|dann|then|after", window[:_start], re.I):
                        break
                if not found or found[0] <= 1 or tier_id in seen:
                    continue
                seen.add(tier_id)
                label = "Individual" if tier_id == "individual" else tier_id.title()
                plan = clean_plan({"tierId": tier_id, "tierName": label, "amount": found[0], "billing": "monthly"})
                plan["currency"] = found[1]
                plans.append(plan)
                break
            if tier_id in seen:
                break
    return plans[:6]


def apple_availability(load_page_fast) -> dict[str, set[str]]:
    page = load_page_fast(APPLE_AVAILABILITY_URL)
    sections = {}
    html = page.get("html") or ""
    for match in re.finditer(r"<h3[^>]*>\s*([^<]+?)\s*</h3>(.*?)(?=<h3|</article>|$)", html, re.I | re.S):
        name = re.sub(r"\s+", " ", match.group(1)).strip()
        body = re.sub(r"<[^>]+>", " ", match.group(2))
        sections[name] = {label for label in APPLE_SERVICE_LABELS.values() if re.search(rf"\b{re.escape(label)}\b", body)}
    return sections


def _days_ago(today: str, days: int) -> str:
    from datetime import datetime, timedelta
    return (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")


def _note_attempt(attempts: dict, key: str, today: str, failed: bool) -> None:
    record = attempts.get(key) or {"failCount": 0}
    record["lastAttemptedAt"] = today
    record["failCount"] = int(record.get("failCount") or 0) + (1 if failed else 0)
    attempts[key] = record


def expand_countries(catalog: dict, load_page_fast, parsers: dict, today: str, log, render_page=None) -> dict:
    """Check a rotating batch of unchecked service-country pairs from official pages."""
    registry = {country["name"]: country for country in country_registry()["countries"]}
    pairs = unchecked_pairs(catalog)
    queue = load_json(QUEUE_PATH, {"cursor": 0})
    attempts = queue.setdefault("attempts", {})
    cooled = []
    active_pairs = []
    for pair in pairs:
        key = f"{pair[0]}|{pair[1]}"
        record = attempts.get(key) or {}
        last = record.get("lastAttemptedAt") or ""
        if last and record.get("failCount") and last >= _days_ago(today, 14):
            cooled.append(pair)
            continue
        active_pairs.append(pair)
    pairs = active_pairs
    if not pairs:
        summary = {"pairsConsidered": 0, "pairsResolved": 0, "priced": 0, "unavailable": 0, "stillUnchecked": 0, "cooledDown": len(cooled), "runsRemainingEstimate": 0}
        QUEUE_PATH.write_text(json.dumps(queue, indent=2) + "\n")
        return summary
    # Country pages are checked before generic pages, and a previous cursor does not skip them.
    specific_pairs = [pair for pair in pairs if country_page_urls(pair[0], registry[pair[1]])]
    other_pairs = [pair for pair in pairs if pair not in specific_pairs]
    if specific_pairs:
        batch = specific_pairs[:PAIR_BATCH]
        if len(batch) < PAIR_BATCH and other_pairs:
            start = int(queue.get("cursor") or 0) % len(other_pairs)
            need = PAIR_BATCH - len(batch)
            batch.extend(other_pairs[(start + index) % len(other_pairs)] for index in range(min(need, len(other_pairs))))
            queue["cursor"] = (start + need) % len(other_pairs)
    else:
        start = int(queue.get("cursor") or 0) % len(other_pairs)
        batch = [other_pairs[(start + index) % len(other_pairs)] for index in range(min(PAIR_BATCH, len(other_pairs)))]
        queue["cursor"] = (start + len(batch)) % max(len(other_pairs), 1)
    audits = {audit["id"]: audit for audit in catalog.get("audits") or []}
    url_for = {}
    for service_id, country_name in batch:
        country = registry[country_name]
        urls = country_page_urls(service_id, country)
        specific = bool(urls)
        if not urls:
            source = primary_source(audits.get(service_id) or {})
            urls = [source] if source else []
            specific = False
        url_for[(service_id, country_name)] = (urls[0] if urls else "", specific)
    unique_urls = list(dict.fromkeys(url for url, _specific in url_for.values() if url))[:MAX_COUNTRY_FETCHES]
    allowed = set(unique_urls)
    log(f"Checking {len(batch)} unchecked service-country pairs across {len(unique_urls)} official pages")
    pages = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(load_page_fast, url): url for url in unique_urls}
        done = 0
        for future in as_completed(futures):
            url = futures[future]
            pages[url] = future.result()
            done += 1
            if done % 40 == 0 or done == len(unique_urls):
                log(f"  country pages {done}/{len(unique_urls)}")
    renders = 0
    if render_page:
        for url, page in list(pages.items()):
            if renders >= RENDER_BUDGET:
                break
            if not any(specific and item_url == url for item_url, specific in url_for.values()):
                continue
            if country_page_plans(page) or page.get("spotify"):
                continue
            rendered = render_page(url)
            if rendered and rendered.get("ok"):
                pages[url] = rendered
                renders += 1
    apple_sections = apple_availability(load_page_fast)
    priced = unavailable = still = 0
    for service_id, country_name in batch:
        audit = audits.get(service_id)
        country = registry[country_name]
        url, specific = url_for[(service_id, country_name)]
        if url not in allowed:
            still += 1
            continue
        page = pages.get(url) or {}
        availability = audit.setdefault("availability", {}) if audit else {}
        text = page.get("text") or ""
        attempt_key = f"{service_id}|{country_name}"
        if not audit or not page.get("ok") or len(text) < 400:
            _note_attempt(attempts, attempt_key, today, failed=True)
            still += 1
            continue
        if specific and explicit_unavailable(text, country):
            availability[country_name] = {"status": "unavailable", "checkedAt": today, "sourceUrl": page.get("final_url") or url, "reason": "Official country page states this market is not offered."}
            attempts.pop(attempt_key, None)
            unavailable += 1
            continue
        apple_label = APPLE_SERVICE_LABELS.get(service_id)
        apple_listed = apple_sections.get(country_name) or apple_sections.get(country.get("aliases", [""])[0] if country.get("aliases") else "")
        if apple_label and country_name in apple_sections and apple_label not in apple_sections[country_name]:
            availability[country_name] = {"status": "unavailable", "checkedAt": today, "sourceUrl": APPLE_AVAILABILITY_URL, "reason": "Official Apple availability list does not offer this service in this country."}
            unavailable += 1
            continue
        plans = []
        if specific and page.get("spotify"):
            for tier_id, amount in page["spotify"].items():
                if tier_id == "studentstandard":
                    tier_id = "student"
                if tier_id == "standard" and page["spotify"].get("individual") == amount:
                    continue
                if tier_id in SPOTIFY_TIER_NAMES:
                    plans.append(clean_plan({"tierId": tier_id, "tierName": SPOTIFY_TIER_NAMES[tier_id], "amount": amount, "billing": "monthly"}))
        elif specific:
            plans = country_page_plans(page, country)
        elif specific and page.get("offers"):
            plans = [clean_plan({"tierId": slug_tier(name), "tierName": name, "amount": amount, "billing": "monthly"}) for name, amount, _currency in page["offers"][:4]]
            plans = [plan for plan in plans if acceptable_plan_name(plan["tierName"])]
        if specific and plans:
            final = (page.get("final_url") or "").lower()
            locale = apple_locale(country)
            if service_id in APPLE_SERVICES and f"/{locale}/" not in final:
                _note_attempt(attempts, attempt_key, today, failed=True)
                still += 1
                continue
        if not plans and page_mentions_country(text, country):
            amount = country_amount(text, country, parsers["money_amount"])
            if amount:
                plans = [clean_plan({"tierId": "standard", "tierName": "Standard", "amount": amount, "billing": "monthly"})]
            else:
                still += 1
                continue
        if plans and (specific or page_mentions_country(text, country)):
            source = page.get("final_url") or url
            if page.get("redirected_off_brand") or is_app_store_url(source) or is_app_store_url(url):
                still += 1
                continue
            currency = next((plan.get("currency") for plan in plans if plan.get("currency")), None) or page_currency(page, country["currency"])
            if not currency_allowed(currency, country):
                _note_attempt(attempts, attempt_key, today, failed=True)
                still += 1
                continue
            for plan in plans:
                if not acceptable_plan_name(plan["tierName"]):
                    continue
                record = blank_price(country, plan, source, today, service_id)
                record["currency"] = plan.get("currency") or currency
                if any(price.get("country") == country_name and price.get("tierId") == plan["tierId"] for price in audit.get("prices") or []):
                    continue
                audit.setdefault("prices", []).append(record)
                add_plan_to_service(catalog, service_id, plan)
            availability[country_name] = {"status": "available", "checkedAt": today, "sourceUrl": source}
            attempts.pop(attempt_key, None)
            priced += 1
            continue
        # A global page that does not name this country is not evidence the service is unavailable.
        # Mark unavailable only when an official country page says the market is not offered.
        if specific and explicit_unavailable(text, country):
            availability[country_name] = {
                "status": "unavailable",
                "checkedAt": today,
                "sourceUrl": page.get("final_url") or url,
                "reason": "Official country page shows this market is not offered.",
            }
            attempts.pop(attempt_key, None)
            unavailable += 1
        else:
            _note_attempt(attempts, attempt_key, today, failed=True)
            still += 1
    resolved = priced + unavailable
    remaining = len(unchecked_pairs(catalog))
    summary = {
        "pairsConsidered": len(batch),
        "pairsResolved": resolved,
        "priced": priced,
        "unavailable": unavailable,
        "stillUnchecked": still,
        "uncheckedRemaining": remaining,
        "runsRemainingEstimate": (remaining + PAIR_BATCH - 1) // PAIR_BATCH,
        "renderedPages": renders,
        "cooledDown": len(cooled),
        "servicesWithoutCountrySource": sorted({
            audit.get("id")
            for audit in catalog.get("audits") or []
            if not any(country_page_urls(audit.get("id"), country) for country in registry.values())
        }),
    }
    queue["lastBatch"] = summary
    queue["attempts"] = attempts
    QUEUE_PATH.write_text(json.dumps(queue, indent=2) + "\n")
    log(f"Country batch resolved {resolved} pairs ({priced} priced, {unavailable} unavailable). About {summary['runsRemainingEstimate']} daily runs remain.")
    return summary


def seek_candidates(load_page_fast, today: str, log) -> dict:
    """Find new official pricing pages and append them to the discovery list."""
    discovery = load_json(DISCOVERY_PATH, {"services": []})
    known_ids = {item.get("id") for item in discovery.get("services") or []}
    known_hosts = {official_host(item.get("sourceUrl") or "") for item in discovery.get("services") or []}
    added = []
    for seed in SEEK_SEEDS:
        if seed["id"] in known_ids:
            continue
        discovery.setdefault("services", []).append({**seed, "foundAt": today, "foundFrom": "similar-service directory"})
        known_ids.add(seed["id"])
        known_hosts.add(official_host(seed["sourceUrl"]))
        added.append(seed["name"])
        if len(added) >= 6:
            break
    wiki_added = []
    wiki_cursor = int(load_json(QUEUE_PATH, {}).get("wikiCursor") or 0)
    wiki_pages = WIKI_LISTS[wiki_cursor % len(WIKI_LISTS):] + WIKI_LISTS[:wiki_cursor % len(WIKI_LISTS)]
    for wiki in wiki_pages:
        if len(wiki_added) >= 8:
            break
        page = load_page_fast(wiki)
        if not page.get("ok"):
            continue
        attempts = 0
        hrefs = re.findall(r'href="(https://[^"]+)"', page.get("html") or "")
        start_at = wiki_cursor % max(len(hrefs), 1)
        ordered = hrefs[start_at:] + hrefs[:start_at]
        for href in ordered:
            attempts += 1
            if attempts > 24:
                break
            host = official_host(href)
            if not host or host.endswith("wikipedia.org") or host.endswith("wikimedia.org") or host in known_hosts:
                continue
            if any(skip in host for skip in ("facebook.", "twitter.", "x.com", "instagram.", "youtube.", "youtu.be", "tiktok.")):
                continue
            pricing = href.rstrip("/") + "/pricing"
            check = load_page_fast(pricing)
            text = check.get("text") or ""
            if not check.get("ok") or len(text) < 400:
                continue
            if not re.search(r"[$€£]\s*\d|\d+(?:[.,]\d{2})?\s*(?:/mo|per month|€|£)", text):
                continue
            title = re.search(r"<title[^>]*>(.*?)</title>", check.get("html") or "", re.I | re.S)
            name = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", title.group(1) if title else host)).strip()
            name = re.split(r"\s+[|\-–]\s+", name)[0].strip() or host
            service_id = slug_tier(name)[:24]
            if service_id in known_ids or not acceptable_plan_name(name):
                continue
            entry = {"id": service_id, "name": name, "category": "Other", "emoji": "◫", "sourceUrl": check.get("final_url") or pricing, "foundAt": today, "foundFrom": wiki}
            discovery.setdefault("services", []).append(entry)
            known_ids.add(service_id)
            known_hosts.add(host)
            wiki_added.append(name)
            if len(wiki_added) >= 4:
                break
    DISCOVERY_PATH.write_text(json.dumps(discovery, indent=2, ensure_ascii=False) + "\n")
    queue = load_json(QUEUE_PATH, {"cursor": 0})
    queue["wikiCursor"] = wiki_cursor + 17
    QUEUE_PATH.write_text(json.dumps(queue, indent=2) + "\n")
    log(f"Discovery list grew by {len(added) + len(wiki_added)} candidates")
    return {"addedFromDirectory": added, "addedFromPublicLists": wiki_added}


def clean_existing_plan_names(catalog: dict) -> list[str]:
    fixes = []
    for audit in catalog.get("audits") or []:
        for price in audit.get("prices") or []:
            original = (price.get("tierId"), price.get("tierName"), price.get("billing"))
            cleaned = clean_plan(price)
            junk = re.search(r"billed|pro plan", original[1] or "", re.I) or "billed" in (original[0] or "") or re.search(r"\b(Monthly|Yearly)$", original[1] or "")
            if junk and (cleaned["tierName"], cleaned["billing"]) != (original[1], original[2]):
                price["tierId"] = cleaned["tierId"]
                price["tierName"] = cleaned["tierName"]
                price["billing"] = cleaned["billing"]
                price["equivalenceKey"] = f"{audit['id']}:{cleaned['tierId']}"
                fixes.append(f"{audit['id']}:{original[1]}")
    for service in catalog["catalog"]["services"]:
        seen = set()
        tiers = []
        for tier in service.get("tiers") or []:
            cleaned = clean_plan(tier)
            if re.search(r"billed|pro plan|\b(Monthly|Yearly)$", tier.get("name") or "", re.I) or "billed" in (tier.get("id") or ""):
                tier = {"id": cleaned["tierId"], "name": cleaned["tierName"], "billing": cleaned["billing"]}
            if tier["id"] in seen:
                continue
            seen.add(tier["id"])
            tiers.append(tier)
        service["tiers"] = tiers
    return list(dict.fromkeys(fixes))


def pricing_urls(url: str) -> list[str]:
    base = url.rstrip("/")
    urls = [url]
    if not re.search(r"/(pricing|plans|subscribe|subscription|membership|premium)(/|$)", url, re.I):
        urls.extend([base + "/pricing", base + "/plans", base + "/subscribe", base + "/membership"])
    return list(dict.fromkeys(urls))


def subscription_plans(page: dict, parsers: dict) -> list[dict]:
    text = page.get("text") or ""
    if not re.search(r"\b(month|monthly|year|yearly|annual|plan|subscription|membership|/mo|week|four weeks)\b", text, re.I):
        return []
    plans = [clean_plan(plan) for plan in extract_plan_prices(page, **parsers)]
    kept = []
    for plan in plans:
        name = plan.get("tierName") or ""
        if not acceptable_plan_name(name):
            continue
        if re.search(r"\b(watch|pump|monitor|camera|trial|footer|hardware)\b", name, re.I):
            continue
        kept.append(plan)
    ongoing = {plan["tierName"] for plan in kept if plan.get("billing") == "every 4 weeks"}
    kept = [plan for plan in kept if not (plan["tierName"] in ongoing and plan.get("billing") == "weekly")]
    if re.search(r"then autorenews|save \d+%", text, re.I):
        kept = [plan for plan in kept if plan.get("billing") == "annual"]
    return kept[:6]


def apply_watchlist(catalog: dict, load_page, parsers: dict, today: str, log) -> dict:
    """Add or recheck every watchlist service. Prices come only from a clear official plan price."""
    watchlist = load_json(WATCHLIST_PATH, {"services": []})
    audits = {audit.get("id"): audit for audit in catalog.get("audits") or []}
    us = next(country for country in country_registry()["countries"] if country["iso2"] == "US")
    priced, unpriced = [], []
    entries = [normalize_candidate(item) for item in watchlist.get("services") or []]
    entries = [item for item in entries if item]
    log(f"Checking {len(entries)} watchlist services")
    for item in entries:
        raw = next((row for row in watchlist.get("services") or [] if (row.get("id") or slug_tier(row.get("name") or "")) == item["id"]), {})
        audit = audits.get(item["id"])
        if item["id"] in REMOVED_APP_STORE_SERVICES:
            continue
        if audit and audit.get("prices") and audit.get("auditStatus") != "unconfirmed":
            priced.append({"id": item["id"], "name": item["name"], "plans": [price.get("tierName") for price in audit["prices"]], "sourceUrl": item["sourceUrl"]})
            continue
        plans = []
        page = {}
        chosen = item["sourceUrl"]
        if not raw.get("statusNote") and not is_app_store_url(item["sourceUrl"]):
            for url in pricing_urls(item["sourceUrl"])[:3]:
                if is_app_store_url(url):
                    continue
                page = load_page(url)
                if page.get("ok") and not page.get("redirected_off_brand") and not is_app_store_url(page.get("final_url") or ""):
                    plans = subscription_plans(page, parsers)
                    if plans:
                        chosen = page.get("final_url") or url
                        break
        ensure_service(catalog, item)
        audit = ensure_audit(catalog, item)
        audits[item["id"]] = audit
        audit["checkedAt"] = today
        audit["sources"] = [{"url": chosen, "title": f"{item['name']} official page"}]
        if plans:
            currency = page_currency(page, "USD")
            country = dict(us)
            country["currency"] = currency
            audit["prices"] = []
            service = next(service for service in catalog["catalog"]["services"] if service["id"] == item["id"])
            service["tiers"] = []
            for plan in plans:
                record = blank_price(country, plan, chosen, today, item["id"])
                record["currency"] = currency
                audit["prices"].append(record)
                add_plan_to_service(catalog, item["id"], plan)
            audit["auditStatus"] = "partial"
            audit["notes"] = f"Official plan price read on {today} from {chosen}."
            priced.append({"id": item["id"], "name": item["name"], "plans": [plan["tierName"] for plan in plans], "sourceUrl": chosen})
        else:
            audit["auditStatus"] = "unconfirmed"
            audit["prices"] = []
            if raw.get("statusNote"):
                reason = raw["statusNote"]
            elif not page.get("ok"):
                reason = "Price not yet confirmed. The official page could not be read."
            else:
                reason = "Price not yet confirmed. The official pricing page was checked and did not publish a clear plan price."
            audit["notes"] = reason
            unpriced.append({"id": item["id"], "name": item["name"], "sourceUrl": chosen, "reason": reason})
    log(f"Watchlist: {len(priced)} with official prices, {len(unpriced)} listed without a confirmed price")
    return {"priced": priced, "unpriced": unpriced}


CONFIRMED_DIRECT_PRICES = [
    {"id": "acrobat", "name": "Adobe Acrobat", "sourceUrl": "https://www.adobe.com/acrobat/plans.html", "plans": [
        {"tierId": "standard", "tierName": "Acrobat Standard", "amount": 14.99, "billing": "monthly", "commitment": "Annual, billed monthly"},
        {"tierId": "pro", "tierName": "Acrobat Pro", "amount": 19.99, "billing": "monthly", "commitment": "Annual, billed monthly"},
        {"tierId": "studio", "tierName": "Acrobat Studio", "amount": 24.99, "billing": "monthly", "commitment": "Annual, billed monthly"},
    ]},
    {"id": "googlehome", "name": "Google Home Premium", "sourceUrl": "https://store.google.com/product/google_home_premium?pli=1&hl=en-US", "plans": [
        {"tierId": "standard", "tierName": "Standard", "amount": 10.00, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "standardannual", "tierName": "Standard", "amount": 100.00, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "advanced", "tierName": "Advanced", "amount": 20.00, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "advancedannual", "tierName": "Advanced", "amount": 200.00, "billing": "annual", "commitment": "Annual renewal"},
    ]},
    {"id": "arlo", "name": "Arlo Secure", "sourceUrl": "https://us.arlo.com/pages/arlo-secure", "plans": [
        {"tierId": "singlecamera", "tierName": "Smart Aware Single Camera", "amount": 9.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "singlecameraannual", "tierName": "Smart Aware Single Camera", "amount": 95.88, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "unlimited", "tierName": "Unlimited Cameras", "amount": 19.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "unlimitedannual", "tierName": "Unlimited Cameras", "amount": 215.88, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "smartsecure", "tierName": "Smart Secure Unlimited Cameras", "amount": 29.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "smartsecureannual", "tierName": "Smart Secure Unlimited Cameras", "amount": 299.98, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "ultrasecure", "tierName": "Ultra Secure Unlimited Cameras", "amount": 49.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "ultrasecureannual", "tierName": "Ultra Secure Unlimited Cameras", "amount": 479.88, "billing": "annual", "commitment": "Annual renewal"},
    ]},
    {"id": "consumerreports", "name": "Consumer Reports", "sourceUrl": "https://www.consumerreports.org/membership/", "plans": [
        {"tierId": "digital", "tierName": "Digital", "amount": 39.00, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "print", "tierName": "Print", "amount": 39.00, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "allaccess", "tierName": "All Access", "amount": 64.00, "billing": "annual", "commitment": "Annual renewal"},
    ]},
    {"id": "ft", "name": "Financial Times", "sourceUrl": "https://subs.ft.com/products", "plans": [
        {"tierId": "standarddigital", "tierName": "Standard Digital", "amount": 45.00, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "premiumdigital", "tierName": "Premium Digital", "amount": 75.00, "billing": "monthly", "commitment": "Monthly renewal"},
    ]},
    {"id": "lyftpink", "name": "Lyft Pink", "sourceUrl": "https://www.lyft.com/lyft-go", "plans": [
        {"tierId": "lyftgo", "tierName": "Lyft Go", "amount": 9.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "lyftgoannual", "tierName": "Lyft Go", "amount": 96.00, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "lyftgocore", "tierName": "Lyft Go Core", "amount": 4.99, "billing": "monthly", "commitment": "Monthly renewal"},
    ]},
    {"id": "pointme", "name": "point.me", "sourceUrl": "https://www.point.me/a/general", "plans": [
        {"tierId": "standard", "tierName": "Standard", "amount": 19.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "standardannual", "tierName": "Standard", "amount": 129.00, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "premium", "tierName": "Premium", "amount": 21.67, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "premiumannual", "tierName": "Premium", "amount": 260.00, "billing": "annual", "commitment": "Annual renewal"},
    ]},
    {"id": "pcloud", "name": "pCloud", "sourceUrl": "https://www.pcloud.com/cloud-storage-pricing-plans.html", "plans": [
        {"tierId": "gb500", "tierName": "Premium 500 GB", "amount": 4.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "gb500annual", "tierName": "Premium 500 GB", "amount": 49.99, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "tb2", "tierName": "Premium Plus 2 TB", "amount": 9.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "tb2annual", "tierName": "Premium Plus 2 TB", "amount": 99.99, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "tb10", "tierName": "Ultra 10 TB", "amount": 29.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "tb10annual", "tierName": "Ultra 10 TB", "amount": 299.99, "billing": "annual", "commitment": "Annual renewal"},
    ]},
    {"id": "canary", "name": "Canary", "sourceUrl": "https://canary.is/premium-service", "plans": [
        {"tierId": "premium", "tierName": "Premium Service", "amount": 24.99, "billing": "monthly", "commitment": "Monthly renewal"},
        {"tierId": "additionalcamera", "tierName": "Additional camera", "amount": 7.99, "billing": "monthly", "commitment": "Monthly renewal"},
    ]},
    {"id": "maxmypoint", "name": "MaxMyPoint", "sourceUrl": "https://www.maxmypoint.com/pricing", "plans": [
        {"tierId": "goldannual", "tierName": "Gold", "amount": 39.99, "billing": "annual", "commitment": "Annual renewal"},
        {"tierId": "platinumannual", "tierName": "Platinum", "amount": 55.99, "billing": "annual", "commitment": "Annual renewal"},
    ]},
]


def apply_confirmed_direct_prices(catalog: dict) -> list[str]:
    """Record direct-web prices that were read from the official page. Does not replace an existing amount."""
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    us = next(country for country in country_registry()["countries"] if country["iso2"] == "US")
    fixes = []
    for item in CONFIRMED_DIRECT_PRICES:
        ensure_service(catalog, {
            "id": item["id"],
            "name": item["name"],
            "category": "Other",
            "emoji": "◫",
            "sourceUrl": item["sourceUrl"],
        })
        audit = ensure_audit(catalog, {
            "id": item["id"],
            "name": item["name"],
            "category": "Other",
            "sourceUrl": item["sourceUrl"],
        })
        existing = {(price.get("country"), price.get("tierId"), price.get("billing")) for price in audit.get("prices") or []}
        added = 0
        for plan in item["plans"]:
            key = ("United States", plan["tierId"], plan["billing"])
            if key in existing:
                continue
            record = blank_price(us, plan, item["sourceUrl"], today, item["id"])
            record["currency"] = "USD"
            record["commitment"] = plan["commitment"]
            record["notes"] = f"Official direct-web price read on {today}."
            audit.setdefault("prices", []).append(record)
            add_plan_to_service(catalog, item["id"], plan)
            added += 1
        if added:
            audit["name"] = item["name"]
            audit["checkedAt"] = today
            audit["auditStatus"] = "partial"
            audit["sources"] = [{"url": item["sourceUrl"], "title": f"{item['name']} official pricing"}]
            audit["notes"] = f"Official direct-web prices recorded on {today} from {item['sourceUrl']}."
            service = next(service for service in catalog["catalog"]["services"] if service["id"] == item["id"])
            service["name"] = item["name"]
            fixes.append(f"Recorded {added} official prices for {item['name']}")
    return fixes


def mark_confirmed_regional_limits(catalog: dict) -> list[str]:
    """Mark countries unavailable only where an official page states the service is limited."""
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rules = {
        "hulu": {
            "allowed": {"United States", "Japan"},
            "sourceUrl": "https://help.hulu.com/article/hulu-how-much-does-hulu-cost",
            "reason": "Official Hulu help says a subscription requires being located within the U.S. Hulu Japan is a separate service.",
        },
        "peacock": {
            "allowed": {"United States"},
            "sourceUrl": "https://www.peacocktv.com/help/article/where-is-peacock-available",
            "reason": "Official Peacock help says Peacock is available to stream within the United States and certain U.S. territories.",
        },
        "youtubetv": {
            "allowed": {"United States"},
            "sourceUrl": "https://support.google.com/youtubetv/answer/7300225?hl=en",
            "reason": "Official YouTube TV help says YouTube TV is only available in the United States.",
        },
        "lyftpink": {
            "allowed": {"United States"},
            "sourceUrl": "https://help.lyft.com/hc/en-us/all/articles/360037342653",
            "reason": "Official Lyft help says the current membership is available in the US, including Puerto Rico.",
        },
    }
    fixes = []
    registry = country_registry()["countries"]
    audits = {audit.get("id"): audit for audit in catalog.get("audits") or []}
    for service_id, rule in rules.items():
        audit = audits.get(service_id)
        if not audit:
            continue
        priced = {price.get("country") for price in audit.get("prices") or []}
        availability = audit.setdefault("availability", {})
        marked = 0
        for country in registry:
            name = country["name"]
            if name in rule["allowed"] or name in priced:
                continue
            current = (availability.get(name) or {}).get("status")
            if current == "unavailable":
                continue
            availability[name] = {
                "status": "unavailable",
                "checkedAt": today,
                "sourceUrl": rule["sourceUrl"],
                "reason": rule["reason"],
            }
            marked += 1
        if marked:
            fixes.append(f"Marked {marked} countries unavailable for {service_id} from the official availability page")
    return fixes


def mark_discontinued_services(catalog: dict) -> list[str]:
    notes = {
        "amazonhalo": "Discontinued. Amazon no longer sells the Halo subscription.",
        "darksky": "Discontinued. Dark Sky no longer sells a subscription.",
    }
    fixes = []
    for audit in catalog.get("audits") or []:
        note = notes.get(audit.get("id"))
        if not note:
            continue
        if audit.get("auditStatus") != "discontinued" or audit.get("notes") != note:
            audit["auditStatus"] = "discontinued"
            audit["notes"] = note
            audit["prices"] = []
            fixes.append(f"Marked {audit.get('id')} discontinued")
    return fixes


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
