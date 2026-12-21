# Global Subscription Index

Worldwide subscription price comparison with live exchange rates and a catalog that rechecks official price pages.

The published research site this project continues is the Global Subscription Index. Prices live in `data/catalog.json`. The page loads that catalog on open and again every 30 minutes, and it also checks the catalog on `main` so a scheduled refresh shows up without a manual edit.

## Automatic updates

`scripts/update_catalog.py`:

1. Fetches live USD exchange rates.
2. Rechecks recorded source pages.
3. Reconfirms a price when the same plan amount is still published.
4. Updates a price only when the source page shows a different amount for that plan.
5. Leaves a price unchanged when the page cannot be read or the plan amount is ambiguous.

GitHub Actions runs that script every day at 08:15 UTC and commits the catalog when it changes.

Run a refresh locally:

```bash
python3 scripts/update_catalog.py
python3 -m http.server 8000
```

Then open `http://127.0.0.1:8000`.

## What stays manual

Taxes, app-store billing, promotions, and eligibility can still change the checkout amount. Historical rows stay labeled until a source check confirms them. User-added services and markets stay on the device that entered them.
