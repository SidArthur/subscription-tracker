# Global Subscription Index

Worldwide subscription price comparison with live exchange rates and a catalog that rechecks official price pages every day.

Prices live in `data/catalog.json`. The page loads that catalog on open and again every 30 minutes. After this repository's `main` branch is updated, the same page also checks the catalog on `main`.

## Automatic updates

`scripts/update_catalog.py` runs the daily job:

1. Fetches live USD exchange rates.
2. Rechecks recorded source pages.
3. Reconfirms a price when the same plan amount is still published.
4. Updates a price only when the source page shows a different amount for that plan.
5. Leaves a price unchanged when the page cannot be read or the plan amount is ambiguous, and still records that the price was rechecked.
6. Looks for new tiers on official pricing pages and adds a tier only when that page publishes a plan name and amount.
7. Checks candidate services in `data/discovery.json` and `data/watchlist.json`. A new service is added only with an official source URL, a checked date, and at least one published plan price.
8. Expands country coverage. Every UN member state and every territory already in the catalog is listed. A country with an official price is marked priced. A country whose official page shows no offer is marked unavailable. A country that has not been checked stays marked not yet checked. Prices are never estimated or copied from another country.

GitHub Actions runs that script every day at 08:15 UTC from `main` and commits the catalog when it changes. Netlify then publishes `main` to the production site.

Add a service Sid has subscribed to by appending it to `data/watchlist.json`:

```json
{
  "id": "example",
  "name": "Example",
  "category": "Other",
  "emoji": "◫",
  "sourceUrl": "https://example.com/pricing"
}
```

The next daily run adds that service if the official page publishes a plan price.

Run a refresh locally:

```bash
python3 scripts/update_catalog.py
python3 -m http.server 8000
```

Then open `http://127.0.0.1:8000`.

## What stays manual

Taxes, app-store billing, promotions, and eligibility can still change the checkout amount. User-added services and markets stay on the device that entered them.
