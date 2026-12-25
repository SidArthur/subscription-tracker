#!/usr/bin/env python3
"""Write the slim catalog, per-service audits, and reject app-store text before save."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
AUDIT_DIR = DATA / "audits"
SLIM_PATH = DATA / "catalog-slim.json"
PRICE_INDEX_PATH = DATA / "price-index.json"
CATALOG_PATH = DATA / "catalog.json"

APP_STORE_SCAN = re.compile(
    r"app store|google play|itunes|in-app|\bin app\b|galaxy store|amazon appstore|appstore|play store|app billing|apple billing|resubscription",
    re.I,
)

REMOVED_SERVICES = {"googleplaypass", "pdfeditor", "trackerdetect", "bubblelevel"}


def compact_price(price: dict) -> dict:
    keys = (
        "country", "tierId", "tierName", "amount", "currency", "billing", "sourceUrl",
        "verifiedAt", "recheckedAt", "excludeFromNewSubscriberRanking", "priceKind",
    )
    compact = {key: price.get(key) for key in keys if price.get(key) not in (None, "")}
    note = price.get("notes") or ""
    if "audiobook" in note.lower() or "differ" in note.lower():
        compact["notes"] = note[:180]
    eligibility = price.get("eligibility") or ""
    if eligibility and "audiobook" in eligibility.lower():
        compact["eligibility"] = eligibility[:180]
    return compact


def slim_catalog(catalog: dict) -> dict:
    slim = {key: value for key, value in catalog.items() if key != "audits"}
    price_index = {}
    availability_index = {}
    audit_index = {}
    for audit in catalog.get("audits") or []:
        service_id = audit.get("id")
        if not service_id:
            continue
        price_index[service_id] = [compact_price(price) for price in audit.get("prices") or []]
        availability_index[service_id] = {
            country: {
                "status": record.get("status"),
                "checkedAt": record.get("checkedAt"),
                "sourceUrl": record.get("sourceUrl"),
            }
            for country, record in (audit.get("availability") or {}).items()
            if (record or {}).get("status") in {"available", "unavailable", "priced"}
        }
        audit_index[service_id] = {
            "id": service_id,
            "name": audit.get("name"),
            "category": audit.get("category"),
            "emoji": audit.get("emoji"),
            "auditStatus": audit.get("auditStatus"),
            "checkedAt": audit.get("checkedAt"),
            "recheckedAt": audit.get("recheckedAt"),
        }
    slim["auditIndex"] = audit_index
    return slim


def price_index_payload(catalog: dict) -> dict:
    slim = slim_catalog(catalog)
    price_index = {}
    availability_index = {}
    for audit in catalog.get("audits") or []:
        service_id = audit.get("id")
        if not service_id:
            continue
        price_index[service_id] = [compact_price(price) for price in audit.get("prices") or []]
        availability_index[service_id] = {
            country: {
                "status": record.get("status"),
                "checkedAt": record.get("checkedAt"),
                "sourceUrl": record.get("sourceUrl"),
            }
            for country, record in (audit.get("availability") or {}).items()
            if (record or {}).get("status") in {"available", "unavailable", "priced"}
        }
    return {
        "generatedAt": catalog.get("generatedAt"),
        "priceIndex": price_index,
        "availabilityIndex": availability_index,
        "auditIndex": slim.get("auditIndex") or {},
    }


def write_published_catalog(catalog: dict) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    keep = set()
    for audit in catalog.get("audits") or []:
        service_id = audit.get("id")
        if not service_id:
            continue
        keep.add(f"{service_id}.json")
        (AUDIT_DIR / f"{service_id}.json").write_text(json.dumps(audit, ensure_ascii=False, separators=(",", ":")))
    for path in AUDIT_DIR.glob("*.json"):
        if path.name not in keep:
            path.unlink()
    CATALOG_PATH.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")))
    SLIM_PATH.write_text(json.dumps(slim_catalog(catalog), ensure_ascii=False, separators=(",", ":")))
    PRICE_INDEX_PATH.write_text(json.dumps(price_index_payload(catalog), ensure_ascii=False, separators=(",", ":")))


def scan_app_store_text(catalog: dict) -> list[str]:
    hits = []
    blobs = {
        "catalog.json": json.dumps(catalog, ensure_ascii=False),
        "catalog-slim.json": json.dumps(slim_catalog(catalog), ensure_ascii=False),
        "price-index.json": json.dumps(price_index_payload(catalog), ensure_ascii=False),
        "index.html": (ROOT / "index.html").read_text(),
        "app.js": (ROOT / "app.js").read_text(),
    }
    for audit_path in sorted(AUDIT_DIR.glob("*.json")) if AUDIT_DIR.exists() else []:
        blobs[f"audits/{audit_path.name}"] = audit_path.read_text()
    for name, text in blobs.items():
        for match in APP_STORE_SCAN.finditer(text):
            start = max(0, match.start() - 40)
            hits.append(f"{name}: {text[start:match.end() + 40].replace(chr(10), ' ')}")
            if len(hits) >= 12:
                return hits
    return hits


def assert_no_app_store(catalog: dict) -> None:
    hits = scan_app_store_text(catalog)
    if hits:
        raise SystemExit("App-store price or billing text is still present:\n" + "\n".join(hits))
