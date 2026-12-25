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
6. Looks for new tiers on official pricing pages and adds a tier only when that page publishes a plan name and amount. Displayed names stay plan names; the billing period is stored separately.
7. Seeks new services from public lists and a directory of similar official pricing pages, writes new candidates into `data/discovery.json`, and adds a service only with an official source URL, a checked date, and at least one published plan price.
8. Reads `data/watchlist.json` on every run. A new entry with a name and an official `sourceUrl` is enough. The next run adds that service when the page publishes a plan price.
9. Works through unchecked service-country pairs for every service, a bounded batch each day, rotating until every pair has been checked. An official country price is recorded. When the official page shows no offer for that country, the country is marked unavailable. A pair stays not yet checked only when the page could not be read. Prices are never estimated or copied from another country.

GitHub Actions runs that script every day at 08:15 UTC from `main` and commits the catalog when it changes. Netlify then publishes `main` to the production site.

Add a service Sid has subscribed to by appending it to `data/watchlist.json`. A name and an official pricing URL are enough:

```json
{
  "name": "Example",
  "sourceUrl": "https://example.com/pricing"
}
```

The next daily run reads that file and adds the service if the official page publishes a plan price.

Run a refresh locally:

```bash
python3 scripts/update_catalog.py
python3 -m http.server 8000
```

Then open `http://127.0.0.1:8000`.

## What stays manual

Taxes, app-store billing, promotions, and eligibility can still change the checkout amount. User-added services and markets stay on the device that entered them.
