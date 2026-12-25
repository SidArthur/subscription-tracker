#!/usr/bin/env python3
"""Refresh exchange rates and recheck published subscription prices."""

from __future__ import annotations

import json
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "catalog.json"
REPORT_PATH = ROOT / "data" / "update-report.json"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
CTX = ssl.create_default_context()

CURRENCY_SYMBOLS = {
    "USD": ["$", "US$", "USD"],
    "EUR": ["€", "EUR"],
    "GBP": ["£", "GBP"],
    "CAD": ["CA$", "C$", "CAD"],
    "AUD": ["A$", "AU$", "AUD"],
    "JPY": ["¥", "￥", "JPY"],
    "INR": ["₹", "Rs", "INR"],
    "BRL": ["R$", "BRL"],
    "MXN": ["MX$", "MXN"],
    "KRW": ["₩", "KRW"],
    "CHF": ["CHF"],
    "SEK": ["kr", "SEK"],
    "NOK": ["kr", "NOK"],
    "DKK": ["kr", "DKK"],
    "PLN": ["zł", "PLN"],
    "TRY": ["₺", "TL", "TRY"],
    "ZAR": ["R", "ZAR"],
    "SGD": ["S$", "SGD"],
    "HKD": ["HK$", "HKD"],
    "NZD": ["NZ$", "NZD"],
    "TWD": ["NT$", "TWD"],
    "THB": ["฿", "THB"],
    "PHP": ["₱", "PHP"],
    "IDR": ["Rp", "IDR"],
    "MYR": ["RM", "MYR"],
    "AED": ["AED", "د.إ"],
    "SAR": ["SAR", "ر.س"],
    "ILS": ["₪", "ILS"],
}

SOURCE_OVERRIDES = {
    "grok": {"url": "https://grok.com/pricing", "label": "Grok pricing"},
    "cursor": {"url": "https://cursor.com/help/account-and-billing/pricing", "label": "Cursor pricing"},
    "claude": {"url": "https://claude.com/pricing", "label": "Claude pricing"},
    "chatgpt": {"url": "https://chatgpt.com/pricing", "label": "ChatGPT pricing"},
}

SPOTIFY_PLAN_ALIASES = {
    "individual": ["individual", "premium individual", "standard", "premium standard"],
    "standard": ["standard", "premium standard"],
    "platinum": ["platinum", "premium platinum"],
    "duo": ["duo", "premium duo"],
    "family": ["family", "premium family", "familiar", "famille", "familia"],
    "student": ["student", "premium student", "estudiantes", "étudiants", "etudiants"],
}
SPOTIFY_PLAN_KEYS = {
    "individual": "individual",
    "personnel": "individual",
    "individuel": "individual",
    "standard": "standard",
    "platinum": "platinum",
    "duo": "duo",
    "family": "family",
    "familiar": "family",
    "famille": "family",
    "familia": "family",
    "student": "student",
    "estudiantes": "student",
    "étudiants": "student",
    "etudiants": "student",
    "premium individual": "individual",
    "premium duo": "duo",
    "premium familiar": "family",
    "premium family": "family",
    "premium para estudiantes": "student",
    "premium student": "student",
}


def log(message: str) -> None:
    print(message, flush=True)


def fetch_fx() -> tuple[dict, str, str]:
    providers = [
        ("ExchangeRate-API", "https://open.er-api.com/v6/latest/USD"),
        ("ExchangeRate-API fallback", "https://api.exchangerate-api.com/v4/latest/USD"),
    ]
    last_error = None
    for name, url in providers:
        try:
            payload = json.loads(http_get(url, timeout=15)["body"])
            rates = payload.get("rates") or {}
            if payload.get("result") == "success" or payload.get("base") == "USD" or payload.get("base_code") == "USD":
                inverted = {"USD": 1.0}
                for code, rate in rates.items():
                    try:
                        rate = float(rate)
                    except (TypeError, ValueError):
                        continue
                    if code != "USD" and rate > 0:
                        inverted[code] = 1.0 / rate
                stamp = payload.get("time_last_update_utc") or payload.get("date") or TODAY
                return inverted, name, str(stamp)
        except Exception as error:  # noqa: BLE001
            last_error = error
    raise RuntimeError(f"FX providers unavailable: {last_error}")


def http_get(url: str, timeout: int = 18) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
    with urllib.request.urlopen(request, timeout=timeout, context=CTX) as response:
        raw = response.read()
        charset = response.headers.get_content_charset() or "utf-8"
        body = raw.decode(charset, "replace")
        return {
            "url": url,
            "final_url": response.geturl(),
            "status": response.status,
            "body": body,
            "content_type": response.headers.get("Content-Type", ""),
        }


def chrome_dump(url: str) -> str | None:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "google-chrome",
        "chromium",
        "chromium-browser",
    ]
    binary = next((path for path in candidates if Path(path).exists() or shutil_which(path)), None)
    if not binary:
        return None
    try:
        result = subprocess.run(
            [binary, "--headless=new", "--disable-gpu", "--no-sandbox", "--virtual-time-budget=8000", "--dump-dom", url],
            check=False,
            capture_output=True,
            timeout=25,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    html = result.stdout.decode("utf-8", "replace")
    return html if len(html) > 500 else None


def shutil_which(name: str) -> str | None:
    from shutil import which
    return which(name)


def visible_text(html: str) -> str:
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text)


def host_changed(original: str, final: str) -> bool:
    left = urlparse(original).hostname or ""
    right = urlparse(final).hostname or ""
    left = left[4:] if left.startswith("www.") else left
    right = right[4:] if right.startswith("www.") else right
    if not left or not right or left == right:
        return False
    # Allow official help/docs shifts on the same registrable brand when the path stays pricing-related.
    brand_left = left.split(".")[-2] if "." in left else left
    brand_right = right.split(".")[-2] if "." in right else right
    return brand_left != brand_right


def parse_amount(raw: str) -> float | None:
    value = raw.strip().replace("\xa0", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d{2}", value):
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", value):
        # 4.499 and 59.900 are thousands separators, not fractional prices.
        value = value.replace(".", "")
    elif re.fullmatch(r"\d+,\d{2}", value) and value.count(",") == 1:
        value = value.replace(",", ".")
    else:
        value = value.replace(",", "")
    try:
        amount = float(value)
    except ValueError:
        return None
    if amount <= 0 or amount > 10_000_000:
        return None
    return amount


def amount_patterns(amount: float) -> list[str]:
    whole = int(amount) if float(amount).is_integer() else None
    patterns = {f"{amount:.2f}", f"{amount:.2f}".replace(".", ","), f"{amount:g}"}
    if whole is not None:
        patterns.add(str(whole))
    # Thousands separators used by some markets.
    if amount >= 1000:
        patterns.add(f"{amount:,.0f}")
        patterns.add(f"{amount:,.2f}")
    return [re.escape(item) for item in patterns if item]


def amount_mentioned(text: str, amount: float) -> bool:
    for pattern in amount_patterns(amount):
        if re.search(rf"(?<!\d){pattern}(?!\d)", text):
            return True
    return False


def nearest_plan_amount(text: str, aliases: list[str], currency: str) -> float | None:
    """Return the amount closest to the plan name, ignoring a later plan's price."""
    lowered = text.lower()
    symbols = CURRENCY_SYMBOLS.get(currency, [currency])
    symbol_alt = "|".join(re.escape(symbol) for symbol in symbols + [currency])
    best = None
    for alias in aliases:
        if len(alias) < 3:
            continue
        for match in re.finditer(re.escape(alias), lowered):
            start = max(0, match.start() - 40)
            window = text[start: match.end() + 90]
            for amount_match in re.finditer(rf"(?:{symbol_alt})\s*([0-9][0-9.,]*)|([0-9][0-9.,]*)\s*(?:{symbol_alt})", window, re.I):
                raw = amount_match.group(1) or amount_match.group(2)
                parsed = parse_amount(raw)
                if parsed is None:
                    continue
                # Distance from the plan name to this amount, in the original text.
                amount_at = start + amount_match.start()
                distance = min(abs(amount_at - match.start()), abs(amount_at - match.end()))
                if best is None or distance < best[0]:
                    best = (distance, parsed)
    return None if best is None else best[1]


def tier_aliases(price: dict) -> list[str]:
    names = []
    for value in (price.get("tierName"), price.get("tierId")):
        if not value:
            continue
        cleaned = re.sub(r"[^a-z0-9+]+", " ", str(value).lower()).strip()
        if cleaned:
            names.append(cleaned)
            names.append(cleaned.replace(" ", ""))
    return list(dict.fromkeys(names))


def nearby_amount(text: str, aliases: list[str], currency: str) -> float | None:
    lowered = text.lower()
    symbols = CURRENCY_SYMBOLS.get(currency, [currency])
    symbol_alt = "|".join(re.escape(symbol) for symbol in symbols + [currency])
    found = []
    for alias in aliases:
        if len(alias) < 3:
            continue
        for match in re.finditer(re.escape(alias), lowered):
            window = text[max(0, match.start() - 40): match.end() + 90]
            for amount_match in re.finditer(rf"(?:{symbol_alt})\s*([0-9][0-9.,]*)|([0-9][0-9.,]*)\s*(?:{symbol_alt})", window, re.I):
                raw = amount_match.group(1) or amount_match.group(2)
                amount = parse_amount(raw)
                if amount is not None:
                    found.append(amount)
    unique = list(dict.fromkeys(found))
    return unique[0] if len(unique) == 1 else None


def money_amount(raw: str) -> float | None:
    """Return the recurring price in a label, ignoring trial lengths such as '3 months'."""
    text = unescape(raw or "")
    money = re.findall(r"(?:[$€£¥￥₹₩₱฿]|US\$|CA\$|A\$|R\$|MX\$|NZ\$|HK\$|S\$|NT\$|Rp|RM|CHF|zł|kr)\s*([0-9][0-9.,]*)|([0-9][0-9.,]*)\s*(?:€|kr|zł|¥|￥)", text)
    amounts = []
    for left, right in money:
        amount = parse_amount(left or right)
        if amount is not None:
            amounts.append(amount)
    if amounts:
        payable = [amount for amount in amounts if amount > 0]
        if not payable:
            return None
        # Trial cards list the intro price first and the regular price after it.
        if re.search(r"\b(after|then|danach|luego|depois|month after|/month after)\b", text, re.I) and len(payable) > 1:
            return payable[-1]
        return payable[-1] if len(payable) > 1 and payable[0] != payable[-1] and payable[0] < payable[-1] else payable[0]
    # Structured fields that are only a number, not trial copy such as "3 months".
    if re.fullmatch(r"\s*\d+(?:[.,]\d{1,2})?\s*", text):
        return parse_amount(text)
    return None


def parse_spotify(html: str) -> dict[str, float]:
    prices: dict[str, float] = {}

    def remember(key: str | None, amount: float | None) -> None:
        if not key or not amount:
            return
        prices[key] = amount
        if key == "standard":
            prices["individual"] = amount
        if key == "individual":
            prices.setdefault("standard", amount)
    # Plan cards show the trial first and the regular price immediately after it.
    for match in re.finditer(
        r">\s*(Individual|Personnel|Individuel|Standard|Platinum|Duo|Family|Familiar|Famille|Familia|Student|Estudiantes|Étudiants|Etudiants)\s*</h3>(.{0,900})",
        html,
        re.I | re.S,
    ):
        key = SPOTIFY_PLAN_KEYS.get(match.group(1).lower())
        window = re.sub(r"<[^>]+>", " ", match.group(2))
        remember(key, money_amount(window))
    for header, raw in re.findall(r'"header"\s*:\s*"(?:Premium )?(?:para )?([^"]+)"\s*,\s*"subheaderPrice"\s*:\s*"([^"]+)"', html):
        key = SPOTIFY_PLAN_KEYS.get(header.strip().lower())
        if key and key not in prices:
            remember(key, money_amount(raw))
    return prices


HARDWARE_OFFER = re.compile(r"\b(iphone|ipad|mac|camera|hub|device|kit|watch|scale)\b", re.I)
OFFER_TYPES = {"offer", "aggregateoffer", "unitpricespecification"}
SANITY_ALLOWLIST = set()


def extract_embedded_offers(html: str) -> list[tuple[str, float, str]]:
    """Read plan names and amounts from embedded JSON on an official page."""
    offers = []
    patterns = [
        r'"name"\s*:\s*"([^"]{2,48})"\s*,\s*"price"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)"?',
        r'"title"\s*:\s*"([^"]{2,48})"\s*,\s*"price"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)"?',
        r'"planName"\s*:\s*"([^"]{2,48})"\s*,\s*"amount"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)"?',
        r'"displayName"\s*:\s*"([^"]{2,48})"\s*,\s*"price"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)"?',
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, html):
            name, raw = match.group(1), match.group(2)
            window = html[max(0, match.start() - 80): match.end() + 120]
            currency_match = re.search(r'"(?:priceCurrency|currency)"\s*:\s*"([A-Z]{3})"', window)
            has_decimal = "." in raw or "," in raw
            # Minor-unit integers such as 900, 6900, and 8900 are cents, not dollars.
            if not has_decimal:
                if not currency_match:
                    continue
                if raw.isdigit() and int(raw) >= 100:
                    continue
            amount = parse_amount(raw)
            if amount:
                offers.append((name, amount, currency_match.group(1) if currency_match else ""))
    return offers


def extract_json_ld_offers(html: str) -> list[tuple[str, float, str]]:
    offers = []
    for block in re.findall(r'(?is)<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            stack.extend(node.values())
            kind = str(node.get("@type") or "").split("/")[-1].lower()
            if kind not in OFFER_TYPES:
                continue
            price = node.get("price") or node.get("lowPrice")
            name = str(node.get("name") or node.get("description") or "")
            currency = str(node.get("priceCurrency") or "")
            if not currency or HARDWARE_OFFER.search(name):
                continue
            raw = str(price)
            if "." not in raw and "," not in raw and raw.isdigit() and int(raw) >= 100:
                continue
            amount = parse_amount(raw) if price is not None else None
            if amount and name:
                offers.append((name, amount, currency))
    return offers


def load_page(url: str) -> dict:
    if url.lower().endswith(".pdf"):
        return {"url": url, "ok": False, "error": "pdf", "html": "", "text": "", "final_url": url}
    try:
        fetched = http_get(url)
    except Exception as error:  # noqa: BLE001
        rendered = chrome_dump(url)
        if not rendered:
            return {"url": url, "ok": False, "error": str(error), "html": "", "text": "", "final_url": url}
        fetched = {"url": url, "final_url": url, "status": 200, "body": rendered, "content_type": "text/html"}
    html = fetched["body"]
    text = visible_text(html)
    if len(re.findall(r"\d+[.,]\d{2}", text)) < 1 and "html" in fetched.get("content_type", "text/html"):
        rendered = chrome_dump(fetched["final_url"])
        if rendered:
            html = rendered
            text = visible_text(html)
    redirected = host_changed(url, fetched["final_url"])
    return {
        "url": url,
        "ok": True,
        "html": html,
        "text": text,
        "final_url": fetched["final_url"],
        "redirected_off_brand": redirected,
        "spotify": parse_spotify(html) if "spotify.com" in (urlparse(fetched["final_url"]).hostname or "") else {},
        "offers": extract_json_ld_offers(html) + extract_embedded_offers(html),
    }


def load_page_fast(url: str) -> dict:
    """Fetch an official page without a browser. Used for the country-coverage batch."""
    if url.lower().endswith(".pdf"):
        return {"url": url, "ok": False, "error": "pdf", "html": "", "text": "", "final_url": url}
    try:
        fetched = http_get(url, timeout=14)
    except Exception as error:  # noqa: BLE001
        return {"url": url, "ok": False, "error": str(error), "html": "", "text": "", "final_url": url}
    html = fetched["body"]
    return {
        "url": url,
        "ok": True,
        "html": html,
        "text": visible_text(html),
        "final_url": fetched["final_url"],
        "redirected_off_brand": host_changed(url, fetched["final_url"]),
        "spotify": parse_spotify(html) if "spotify.com" in (urlparse(fetched["final_url"]).hostname or "") else {},
        "offers": extract_json_ld_offers(html) + extract_embedded_offers(html),
    }


def monthly_usd(amount: float, currency: str, billing: str, fx: dict) -> float | None:
    rate = fx.get(currency or "USD")
    if not rate or amount is None:
        return None
    monthly = amount / 12 if billing == "annual" else amount
    return monthly * rate


def within_sanity_band(service_id: str, price: dict, amount: float, fx: dict, references: dict) -> bool:
    if service_id in SANITY_ALLOWLIST:
        return True
    reference = references.get((service_id, price.get("tierId"))) or references.get(service_id)
    candidate = monthly_usd(amount, price.get("currency") or "USD", price.get("billing") or "monthly", fx)
    if reference is None or candidate is None or reference <= 0:
        return True
    return 0.15 * reference <= candidate <= 5 * reference


def update_price(price: dict, page: dict) -> str:
    price["recheckedAt"] = TODAY
    if not page.get("ok"):
        return "fetch_failed"
    if page.get("redirected_off_brand"):
        return "redirect_skipped"
    aliases = tier_aliases(price)
    current = float(price["amount"])
    currency = price.get("currency") or "USD"

    parsed = None
    if page.get("spotify"):
        tier = str(price.get("tierId") or "").lower()
        if tier == "studentstandard":
            tier = "student"
        if tier in page["spotify"]:
            parsed = page["spotify"][tier]
    offer_amounts = []
    if parsed is None:
        for name, amount, offer_currency in page.get("offers") or []:
            if offer_currency and offer_currency != currency:
                continue
            label = re.sub(r"[^a-z0-9+]+", " ", name.lower())
            if re.search(r"\b(sale|holiday|promo|first \d+ months?|introductory)\b", name, re.I):
                continue
            if any(alias in label for alias in aliases if len(alias) >= 3):
                offer_amounts.append(amount)
        unique_offers = list(dict.fromkeys(offer_amounts))
        if len(unique_offers) == 1:
            parsed = unique_offers[0]
    if parsed is None:
        parsed = nearby_amount(page["text"], aliases, currency)

    tier_key = str(price.get("tierId") or "").lower()
    if tier_key == "studentstandard":
        tier_key = "student"
    dedicated = (bool(page.get("spotify")) and tier_key in page["spotify"]) or len(set(offer_amounts)) == 1
    if parsed is not None and price.get("billing") == "annual" and current > 0 and parsed < current / 6:
        return "unconfirmed"
    if parsed is not None and not within_sanity_band(price.get("serviceId") or "", price, parsed, price.get("_fx") or {}, price.get("_references") or {}):
        return "unconfirmed"
    if dedicated and parsed is not None and abs(parsed - current) >= 0.009:
        # Amount changes are accepted only from a plan-specific parser.
        price["previousAmount"] = current
        price["amount"] = parsed
        price["verifiedAt"] = TODAY
        note = price.get("notes") or ""
        note = note.replace(f"{current:g}", f"{parsed:g}").replace(f"{current:.2f}", f"{parsed:.2f}")
        price["notes"] = (note + f" Price rechecked {TODAY}; previous amount {current:g}.").strip()
        return "changed"

    # A plan-specific amount that disagrees with the catalog is not a reconfirmation,
    # even if the old amount still appears somewhere else on the page.
    if parsed is not None and abs(parsed - current) >= 0.009:
        return "unconfirmed"

    if parsed is not None and abs(parsed - current) < 0.009:
        price["verifiedAt"] = TODAY
        return "reconfirmed"

    nearest = nearest_plan_amount(page["text"], aliases, currency)
    if nearest is not None and abs(nearest - current) < 0.009:
        price["verifiedAt"] = TODAY
        return "reconfirmed"

    return "unconfirmed"


def sync_catalog_amount(catalog: dict, service_id: str, price: dict) -> None:
    service = next((item for item in catalog["catalog"]["services"] if item.get("id") == service_id), None)
    if not service:
        return
    for market in service.get("countries") or []:
        if market.get("c") == price.get("country") and market.get("cur") == price.get("currency"):
            market.setdefault("p", {})[price["tierId"]] = price["amount"]


def dedupe_sources(audit: dict) -> None:
    seen = set()
    unique = []
    for source in audit.get("sources") or []:
        url = source.get("url")
        if not url or url in seen:
            continue
        seen.add(url)
        unique.append(source)
    audit["sources"] = unique


def main() -> None:
    from expand import (
        apply_data_fixes,
        coverage_report,
        discover_services,
        discover_tiers,
        apply_watchlist,
        expand_countries,
        ensure_service,
        mark_existing_availability,
        seek_candidates,
    )

    catalog = json.loads(CATALOG_PATH.read_text())
    fixes = apply_data_fixes(catalog)
    fx_preview = catalog.get("bundledFx") or {"USD": 1.0}
    references = {}
    for audit in catalog.get("audits") or []:
        for price in audit.get("prices") or []:
            if price.get("country") != "United States" or price.get("amount") is None:
                continue
            value = monthly_usd(float(price["amount"]), price.get("currency") or "USD", price.get("billing") or "monthly", fx_preview)
            if value:
                references[(audit["id"], price.get("tierId"))] = value
        for price in audit.get("prices") or []:
            price["serviceId"] = audit.get("id")
            price["_fx"] = fx_preview
            price["_references"] = references
    if fixes:
        log("Applied data fixes: " + "; ".join(fixes))
    fx, fx_provider, fx_stamp = fetch_fx()
    catalog["bundledFx"] = {**catalog.get("bundledFx", {}), **fx}
    catalog["fxUpdatedAt"] = fx_stamp
    catalog["fxProvider"] = fx_provider

    for service_id, meta in SOURCE_OVERRIDES.items():
        catalog.setdefault("sourceMeta", {})[service_id] = meta

    urls = []
    for audit in catalog["audits"]:
        dedupe_sources(audit)
        if audit.get("id") in SOURCE_OVERRIDES:
            official = SOURCE_OVERRIDES[audit["id"]]["url"]
            audit.setdefault("sources", []).insert(0, {"url": official, "title": SOURCE_OVERRIDES[audit["id"]]["label"]})
            dedupe_sources(audit)
            for price in audit.get("prices") or []:
                source = price.get("sourceUrl") or ""
                if "cursor.com/pricing" in source and audit["id"] in {"cursor", "grok"}:
                    price["sourceUrl"] = official
        for source in audit.get("sources") or []:
            if source.get("url"):
                urls.append(source["url"])
        for price in audit.get("prices") or []:
            if price.get("sourceUrl"):
                urls.append(price["sourceUrl"])
    unique_urls = list(dict.fromkeys(urls))
    log(f"Fetching {len(unique_urls)} source pages")

    pages: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(load_page, url): url for url in unique_urls}
        done = 0
        for future in as_completed(futures):
            url = futures[future]
            pages[url] = future.result()
            done += 1
            if done % 25 == 0 or done == len(unique_urls):
                log(f"  fetched {done}/{len(unique_urls)}")

    summary = {
        "checkedAt": TODAY,
        "pagesFetched": sum(1 for page in pages.values() if page.get("ok")),
        "pagesFailed": sum(1 for page in pages.values() if not page.get("ok")),
        "pricesChanged": 0,
        "pricesReconfirmed": 0,
        "pricesUnconfirmed": 0,
        "pricesSkipped": 0,
        "pricesRechecked": 0,
        "changes": [],
    }

    for audit in catalog["audits"]:
        confirmed = 0
        for price in audit.get("prices") or []:
            page = pages.get(price.get("sourceUrl") or "")
            if not page:
                summary["pricesSkipped"] += 1
                continue
            result = update_price(price, page)
            summary["pricesRechecked"] += 1
            if result == "changed":
                summary["pricesChanged"] += 1
                confirmed += 1
                sync_catalog_amount(catalog, audit["id"], price)
                summary["changes"].append({
                    "service": audit["id"],
                    "country": price.get("country"),
                    "tier": price.get("tierId"),
                    "from": price.get("previousAmount"),
                    "to": price.get("amount"),
                    "currency": price.get("currency"),
                    "sourceUrl": price.get("sourceUrl"),
                })
            elif result == "reconfirmed":
                summary["pricesReconfirmed"] += 1
                confirmed += 1
            elif result in {"fetch_failed", "redirect_skipped"}:
                summary["pricesSkipped"] += 1
            else:
                summary["pricesUnconfirmed"] += 1
        if confirmed:
            audit["checkedAt"] = TODAY
            total = len(audit.get("prices") or [])
            audit["auditStatus"] = "verified" if confirmed == total and total else "partial"
            note = f"Auto-checked {TODAY}: {confirmed}/{total} recorded prices reconfirmed or updated from source pages."
            previous = re.sub(r"\s*Auto-checked \d{4}-\d{2}-\d{2}:[^.]*\.?", "", audit.get("notes") or "").strip()
            audit["notes"] = f"{previous} {note}".strip()
        else:
            audit["recheckedAt"] = TODAY

    parsers = {
        "parse_spotify": parse_spotify,
        "extract_json_ld_offers": extract_json_ld_offers,
        "nearby_amount": nearby_amount,
        "money_amount": money_amount,
    }
    seek_summary = seek_candidates(load_page_fast, TODAY, log)
    watchlist_summary = apply_watchlist(catalog, load_page, parsers, TODAY, log)
    discovery_summary = discover_services(catalog, load_page, parsers, TODAY, log)
    tier_summary = discover_tiers(catalog, pages, parsers, TODAY, log)
    from country_sources import apply_availability_lists, expand_price_pages
    official_sources = {"checkedAt": TODAY, "sourcesWorked": []}
    apply_availability_lists(catalog, TODAY, official_sources)
    expand_price_pages(catalog, TODAY, official_sources, render_google_one=True)
    country_summary = expand_countries(catalog, load_page_fast, parsers, TODAY, log, render_page=load_page)
    country_summary["officialSources"] = {key: official_sources[key] for key in official_sources if key != "googleOneSupported"}
    apply_data_fixes(catalog)
    for audit in catalog.get("audits") or []:
        ensure_service(catalog, {
            "id": audit.get("id"),
            "name": audit.get("name"),
            "category": audit.get("category") or "Other",
            "emoji": audit.get("emoji") or "◫",
            "sourceUrl": ((audit.get("sources") or [{}])[0].get("url") or "https://example.invalid"),
        })
    mark_existing_availability(catalog, TODAY)
    coverage = coverage_report(catalog)
    (ROOT / "data" / "coverage.json").write_text(json.dumps(coverage, indent=2, ensure_ascii=False) + "\n")

    catalog["checkedAt"] = TODAY
    catalog["generatedAt"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    catalog["catalog"]["lastUpdated"] = TODAY
    catalog["lastUpdated"] = TODAY
    catalog["updateSummary"] = {key: summary[key] for key in summary if key != "changes"}
    catalog["discoverySummary"] = discovery_summary
    catalog["seekSummary"] = seek_summary
    catalog["watchlistSummary"] = {
        "priced": len(watchlist_summary.get("priced") or []),
        "unpriced": len(watchlist_summary.get("unpriced") or []),
    }
    catalog["tierDiscoverySummary"] = {"tiersAdded": [
        {"service": item.get("service"), "tier": item.get("tier"), "name": item.get("tierName"), "country": item.get("country")}
        for item in (tier_summary.get("tiersAdded") or [])
    ]}
    catalog["countryExpansion"] = country_summary
    catalog["coverage"] = {
        "countriesInRegistry": coverage["countriesInRegistry"],
        "unMembers": coverage["unMembers"],
        "unMembersWithAnyOfficialPrice": coverage["unMembersWithAnyOfficialPrice"],
        "distinctMarketsWithAnyOfficialPrice": coverage["distinctMarketsWithAnyOfficialPrice"],
        "serviceCountryPairs": coverage["serviceCountryPairs"],
    }
    added_ids = {item.get("id") for item in discovery_summary.get("servicesAdded") or []}
    report_services = []
    for audit in catalog["audits"]:
        if audit.get("id") not in added_ids:
            continue
        report_services.append({
            "id": audit.get("id"),
            "name": audit.get("name"),
            "sourceUrl": (audit.get("sources") or [{}])[0].get("url"),
            "plans": [
                {"name": price.get("tierName"), "amount": price.get("amount"), "currency": price.get("currency"), "billing": price.get("billing")}
                for price in audit.get("prices") or []
            ],
            "checkedAt": audit.get("checkedAt"),
        })
    discovery_summary = {**discovery_summary, "servicesAdded": report_services, "candidatesFound": seek_summary}
    catalog["discoverySummary"] = discovery_summary
    for audit in catalog.get("audits") or []:
        for price in audit.get("prices") or []:
            price.pop("serviceId", None)
            price.pop("_fx", None)
            price.pop("_references", None)
    from publish import assert_no_app_store, write_published_catalog
    write_published_catalog(catalog)
    assert_no_app_store(catalog)
    REPORT_PATH.write_text(json.dumps({
        **summary,
        "discovery": discovery_summary,
        "tiers": tier_summary,
        "countryExpansion": country_summary,
        "watchlist": watchlist_summary,
        "coverage": {key: coverage[key] for key in coverage if key != "services"},
        "fixes": fixes,
    }, indent=2, ensure_ascii=False))
    log(json.dumps(catalog["updateSummary"], indent=2))
    log(f"Wrote {CATALOG_PATH}")


if __name__ == "__main__":
    started = time.time()
    main()
    log(f"Finished in {time.time() - started:.1f}s")
