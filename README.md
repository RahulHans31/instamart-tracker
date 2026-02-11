# Instamart Availability Tracker

This tracker uses the Instamart APIs discovered in your HAR to check product availability for one or more pincodes.

## What You Need
- A valid browser cookie for swiggy.com (see **Why cookies?** below).
- Product IDs (the part after `/instamart/item/` in the URL).
- Pincodes to check.

## Why do we need cookies?

Swiggy’s Instamart API is protected by **AWS WAF** (Web Application Firewall). Scripts that call the API without a browser-style session get blocked or shown a challenge page. Cookies are how we look like a normal browser session:

| Purpose | What’s in the cookie |
|--------|-----------------------|
| **Session** | `sid`, `tid` – identify your logged-in session |
| **Location** | `lat`, `lng`, `address`, `addressId` – your selected delivery location |
| **Anti-bot** | `aws-waf-token` – proves the request came from a real browser that passed the challenge |
| **Device** | `deviceId`, `platform` – client info the API expects |

We don’t store your password or log in ourselves. The flow is: **you** log in once in a browser (or run the cookie refresher), we **reuse** that session cookie for API calls. When the cookie expires or WAF blocks us, you’ll see “WAF challenge detected” – then run the refresher again or paste a new cookie.

## Quick Start
1. Use `config.example.json` as a template and create `config.json` in the same folder.
2. **Get a cookie** (one-time or when you see “WAF challenge detected”):
   ```powershell
   python refresh_cookies.py --wait
   ```
   This opens a browser, sets location, and writes the cookie to `config.json` and `cookies.txt`. You can use either.
3. Run:

```powershell
python tracker.py --once
```

To poll continuously, omit `--once`.

**Where the script looks for the cookie (in order):** `--cookie` → `config.auth.cookie` → `cookies.txt` in the same folder as `config.json`. So you only need to run the refresher once; it updates both places.

## Automated cookie refresh (headed browser)
When you run the tracker with no cookie or when Swiggy’s WAF blocks a request, the tracker can **automatically** open a headed (visible) browser and run the cookie refresher:

1. A Chrome window opens and loads Instamart.
2. It waits **60 seconds** so you can complete any challenge (e.g. “I’m not a robot”) in the browser.
3. It sets location, saves cookies to `config.json` and `cookies.txt`, then closes.
4. The tracker retries with the new cookie (up to 2 refresh attempts in `--once` mode).

No need to run `refresh_cookies.py` by hand unless you want to refresh without running the tracker.

## Headless browser stock check (tracker_browser.py)
Check stock using a **headless browser**: set pincode in the session (via select-location), then call the item API from the same browser context so requests use the same cookies.

```powershell
# After running refresh_cookies once (so .pw-profile has a valid session):
python tracker_browser.py --headless --persistent --limit-pincodes 2 --limit-products 1
```

- **--persistent** – Use the same profile as `refresh_cookies.py` (`.pw-profile`). Run `refresh_cookies.py --wait` once so this profile has passed WAF.
- **--headless** – Run without a visible window.
- **--limit-pincodes / --limit-products** – Limit how many to check (0 = all).

The script sets location per pincode (from config), then for each product either captures the item API response when the page loads, or falls back to `context.request.get()` with the pincode’s store IDs from `config.store_overrides`. If the item API returns 403/WAF even in the browser context, run `refresh_cookies.py --wait` again (headed) to refresh the session, then retry.

## Continuous mode (every 5 minutes)
To run the stock tracker **continuously** — check all products on all pincodes every 5 minutes, send Telegram alerts when in stock, and auto-refresh cookies on WAF/expiry:

```powershell
python run_continuous.py
```

- Default interval: **300 seconds (5 min)**. Override with `--interval 600` for 10 minutes.
- Runs `tracker_browser.py --persistent --headless` in a loop. Telegram and auto cookie refresh are enabled by default.
- Stop with **Ctrl+C**. On Windows you can run `run_continuous.bat`.

## Cookie Refresher (manual, Playwright)
To refresh cookies without running the tracker:

```powershell
python refresh_cookies.py --wait
```

Notes:
- Use `--headless` to run without a visible browser.
- If you see a challenge page, complete it and press Enter in the terminal.
- If Playwright is missing browsers, run:

```powershell
python -m playwright install chromium
```

## Discover Store IDs For Delhi + Gurugram
This scans pincode ranges, filters Delhi/Gurugram using the India Post API, and resolves Instamart store IDs.
It updates `config.json` with `pincodes` and `store_overrides` and also writes `stores_by_pincode.json`.

```powershell
python discover_stores.py --resume
```

Options:
- `--range 110001-110999` (repeatable)
- `--delay 0.1` (seconds between pincodes)
- `--limit 50` (for quick tests)
- `--replace` (overwrite existing `pincodes` and `store_overrides`)

## Getting the Cookie Manually (Fallback)
If you prefer not to use the refresher:

1. Open `https://www.swiggy.com/instamart` and set your location.
2. Open DevTools → Network.
3. Click any request to `https://www.swiggy.com/api/instamart/item/v2/...`.
4. In Request Headers, copy the entire `Cookie` header value.
5. Paste it into `config.json` at `auth.cookie`, or save it into `cookies.txt` (one line, same folder as `config.json`).

The cookie expires. When you see `WAF challenge detected`, get a fresh cookie the same way.

## Config Notes
- `pincodes`: list of pincodes to check.
- `products`: list of product IDs and labels.
- `poll_seconds`: interval for continuous mode.
- `store_overrides`: optional store IDs per pincode.

If you already know store IDs (from HAR), you can set:

```json
"store_overrides": {
  "110016": {
    "storeId": "1404584",
    "primaryStoreId": "1404584",
    "secondaryStoreId": "1398755"
  }
}
```

If `store_overrides` is not set, the script resolves store IDs using:
- `/api/instamart/maps/suggestions`
- `/api/instamart/maps/address-widgets`
- `/api/instamart/home/select-location/v2`
- Instamart HTML (`storeDetailsV2`)

## Debugging
Use `--dump debug` to save raw item responses. This helps tune availability parsing:

```powershell
python tracker.py --once --dump debug
```

## Availability Parsing
The tracker uses heuristics (inStock/isAvailable/availabilityStatus/stock/inventory). If results show `UNKNOWN`, inspect the dumped JSON and adjust the parsing logic in `tracker.py`.
