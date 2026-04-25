# 妈妈的机票监控 · Mom's Flight Watcher

Daily price tracker for **Melbourne → Kunming (MEL → KMG)** round-trip flights.
Runs on GitHub Actions, stores history in a committed JSON file, and serves a
Chinese-language dashboard from GitHub Pages for your mom to bookmark.

## How it works

```
 ┌──────────────┐   daily cron   ┌──────────────┐   commit   ┌──────────────┐
 │ GitHub       │ ─────────────▶ │ Amadeus API  │ ────────▶  │ docs/        │
 │ Actions      │                │ (free tier)  │            │ data.json    │
 └──────────────┘                └──────────────┘            └──────┬───────┘
                                                                    │
                                                             GitHub │ Pages
                                                                    ▼
                                                          ┌──────────────────┐
                                                          │ docs/index.html  │ ← mom bookmarks this
                                                          └──────────────────┘
```

Every day the workflow:

1. Scans ~30 departure dates over the next 90 days
2. Finds the cheapest round-trip (21-day default) for each
3. Appends today's minimum to `history` in `data.json`
4. Computes a verdict: 好价格 / 价格适中 / 价格偏高
5. Commits `data.json` back to `main`, which refreshes the page

## Setup

### 1. Get Amadeus API keys (free)

1. Sign up at <https://developers.amadeus.com/register>
2. Create a new "Self-Service" app
3. Copy the **API Key** and **API Secret**
4. You're on the **test environment** by default — that's fine for this use case.
   Free tier quota is plenty for ~30 calls/day.

### 2. Create the repo

```bash
git init flight-watcher
cd flight-watcher
# ... copy all files from this project in ...
git add .
git commit -m "init"
git branch -M main
git remote add origin git@github.com:YOURUSER/flight-watcher.git
git push -u origin main
```

### 3. Add the secrets

In your repo → **Settings → Secrets and variables → Actions → New repository secret**:

- `AMADEUS_CLIENT_ID`
- `AMADEUS_CLIENT_SECRET`

### 4. Turn on GitHub Pages

**Settings → Pages**:
- Source: **Deploy from a branch**
- Branch: **main**, folder: **/docs**

After a minute your page is live at
`https://YOURUSER.github.io/flight-watcher/`.

Send your mom this link, tell her to add it to her home screen.

### 5. Run it once manually

Go to the **Actions** tab → **Daily flight price check** → **Run workflow**.
After 1–2 minutes the page will show real data.

## Local testing

```bash
pip install -r requirements.txt
cp .env.example .env
# edit .env with your keys
export $(cat .env | xargs)
python fetch_prices.py
```

Then open `docs/index.html` in a browser (or `python -m http.server --directory docs 8000`).

## Tuning

All knobs are env vars, configurable via the workflow or `.env`:

| Var                 | Default | Meaning                                       |
|---------------------|---------|-----------------------------------------------|
| `ORIGIN`            | `MEL`   | IATA code of origin airport                   |
| `DESTINATION`       | `KMG`   | IATA code of destination                      |
| `TRIP_LENGTH_DAYS`  | `21`    | Round-trip length                             |
| `SCAN_DAYS_AHEAD`   | `90`    | How far into the future to scan               |
| `SCAN_STEP_DAYS`    | `3`     | Gap between scanned departure dates           |

Roughly `SCAN_DAYS_AHEAD / SCAN_STEP_DAYS` API calls per run. Keep it under
~50 to stay comfortable inside the free tier if running daily.

## Going to production

When you're happy with the test data, flip `AMADEUS_BASE` in `fetch_prices.py`
from `test.api.amadeus.com` to `api.amadeus.com`. The production endpoint needs
a paid plan but returns real bookable fares from more carriers. For a watcher
that just tells mom "should I buy", the test env is usually accurate enough —
use it until you see the numbers diverge meaningfully from Google Flights.

## Verdict thresholds

Currently hard-coded in `compute_verdict()`:

- `today_min ≤ avg × 0.90` → 好价格（绿）
- `today_min ≤ avg × 1.10` → 价格适中（黄）
- else → 价格偏高（红）

Needs at least 5 days of history before it starts calling verdicts. Tweak as you
learn the route's real volatility.
