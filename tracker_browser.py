"""
Swiggy Instamart Stock Tracker with Telegram Alerts.
Checks product availability across pincodes and sends Telegram notifications on stock changes.

Usage:
  python tracker_browser.py --persistent --headless
  python tracker_browser.py --pincode 110016 --product-id 6V9XEHZZG4 --persistent --headless
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import requests as http_requests
from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tracker

BASE_URL = tracker.BASE_URL
INSTAMART_URL = tracker.INSTAMART_URL
DEFAULT_UA = tracker.DEFAULT_UA

MAX_AUTO_REFRESHES = 3


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


# ─── Telegram ────────────────────────────────────────────────────────────────

def send_telegram(bot_token: str, chat_id: str, text: str, parse_mode: str = "HTML") -> bool:
    """Send a Telegram message. Returns True on success."""
    if not bot_token or not chat_id:
        return False
    try:
        resp = http_requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True},
            timeout=10,
        )
        return resp.status_code == 200
    except Exception as e:
        log(f"  Telegram error: {e}")
        return False


def format_stock_alert(product_label: str, product_id: str, pincode: str, status: str) -> str:
    """Format a single IN_STOCK alert message."""
    item_url = f"https://www.swiggy.com/instamart/item/{product_id}"
    if status == "IN_STOCK":
        return (
            f"<b>IN STOCK</b>\n\n"
            f"<b>{product_label}</b>\n"
            f"Pincode: <code>{pincode}</code>\n\n"
            f"<a href=\"{item_url}\">Open on Swiggy Instamart</a>"
        )
    return ""


def format_summary_message(products: list, results_summary: dict, total_pincodes: int,
                           total_checked: int, refreshes: int, elapsed_s: float) -> str:
    """Format the final summary message for Telegram."""
    lines = ["<b>Instamart Stock Check Complete</b>\n"]
    ts = datetime.now().strftime("%d %b %Y, %I:%M %p")
    lines.append(f"<i>{ts}</i>\n")

    any_in_stock = False
    for product in products:
        pid = product["id"]
        label = product.get("label") or pid
        s = results_summary.get(pid, {})
        in_pins = s.get("in_stock", [])
        out_count = len(s.get("out_of_stock", []))
        err_count = len(s.get("error", []))
        item_url = f"https://www.swiggy.com/instamart/item/{pid}"

        if in_pins:
            any_in_stock = True
            lines.append(f"\n<b>{label}</b>")
            lines.append(f"IN_STOCK at <b>{len(in_pins)}</b> pincode(s):")
            # Show up to 15 pincodes, then "and X more"
            shown = in_pins[:15]
            lines.append(f"<code>{', '.join(shown)}</code>")
            if len(in_pins) > 15:
                lines.append(f"<i>...and {len(in_pins) - 15} more</i>")
            lines.append(f"<a href=\"{item_url}\">Buy Now</a>")
        else:
            lines.append(f"\n<b>{label}</b>  —  OUT_OF_STOCK ({out_count} pincodes)")

    lines.append(f"\n\nChecked {total_checked} combinations | {total_pincodes} pincodes")
    mins = int(elapsed_s // 60)
    secs = int(elapsed_s % 60)
    lines.append(f"Time: {mins}m {secs}s" + (f" | Refreshed cookies {refreshes}x" if refreshes else ""))

    return "\n".join(lines)


# ─── Location & API ──────────────────────────────────────────────────────────

def set_location(request, pincode: str) -> bool:
    """Set location for this pincode via API. Returns True on success."""
    try:
        sugg = request.get(
            f"{BASE_URL}/api/instamart/maps/suggestions",
            params={"input": pincode},
            headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
            timeout=15000,
        )
        sugg_data = sugg.json()
        if not sugg_data.get("data"):
            log(f"  No location suggestions for pincode {pincode}")
            return False

        place_id = sugg_data["data"][0]["place_id"]
        addr = request.get(
            f"{BASE_URL}/api/instamart/maps/address-widgets",
            params={"intent": "ANY", "service_line": "INSTAMART",
                    "address_type": "OTHERS", "address_action": "NEW", "place_id": place_id},
            headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
            timeout=15000,
        )
        addr_data = addr.json()["data"]["address"]
        lat = float(addr_data["location"]["lat"])
        lng = float(addr_data["location"]["lng"])
        formatted = addr_data.get("metadata", {}).get("formattedAddress", "")

        payload = {"lat": lat, "lng": lng, "address": formatted,
                   "addressId": "", "annotation": formatted or "other", "clientId": "INSTAMART-APP"}
        resp = request.post(
            f"{BASE_URL}/api/instamart/home/select-location/v2",
            data=json.dumps({"data": payload}),
            headers={"accept": "application/json, text/plain, */*",
                     "content-type": "application/json", "referer": INSTAMART_URL},
            timeout=15000,
        )
        return resp.status == 200
    except Exception as e:
        log(f"  Location error: {e}")
        return False


def fetch_product(request, product_id: str, store_ids: dict, debug: bool = False):
    """Call complimentary-item API (and widgets fallback).
    Returns (data, api_name) or (None, "WAF") on block."""
    apis = [
        (f"{BASE_URL}/api/instamart/complimentary-item/v2/{product_id}", "complimentary-item"),
        (f"{BASE_URL}/api/instamart/item/v2/{product_id}/widgets", "widgets"),
    ]
    params = {"storeId": store_ids.get("storeId", ""),
              "primaryStoreId": store_ids.get("primaryStoreId", "")}
    if store_ids.get("secondaryStoreId"):
        params["secondaryStoreId"] = store_ids["secondaryStoreId"]

    for api_url, api_name in apis:
        try:
            resp = request.get(api_url, params=params,
                               headers={"referer": f"{INSTAMART_URL}/item/{product_id}"}, timeout=15000)
            if debug:
                log(f"  [debug] {api_name} -> {resp.status}")
            if resp.status == 200:
                try:
                    data = resp.json()
                except Exception:
                    return None, "WAF"
                if isinstance(data, dict) and ("data" in data or "statusCode" in data):
                    return data, api_name
                return None, "WAF"
            elif resp.status in (202, 403):
                return None, "WAF"
        except Exception as e:
            if debug:
                log(f"  [debug] {api_name} error: {e}")
    return None, None


# ─── Cookie helpers ──────────────────────────────────────────────────────────

def load_cookies_for_playwright(config_path: str) -> list:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cookies_json = os.path.join(script_dir, "cookies.json")
    if os.path.isfile(cookies_json):
        try:
            with open(cookies_json, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [c for c in data if "swiggy.com" in (c.get("domain") or "")]
        except Exception:
            pass
    config = tracker.load_config(config_path)
    cookie_str = tracker.get_cookie(config, "", config_path)
    if not cookie_str:
        return []
    cookies = []
    for part in cookie_str.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip():
            cookies.append({"name": name.strip(), "value": value.strip(),
                            "domain": ".swiggy.com", "path": "/"})
    return cookies


def auto_refresh_cookies(script_dir: str, wait_seconds: int = 25) -> bool:
    """Refresh cookies using a HEADED browser (WAF needs visible browser).
    Returns True on success."""
    log("\n--- Auto-refreshing cookies (headed browser) ---")
    pw_profile = os.path.join(script_dir, ".pw-profile")
    try:
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=pw_profile,
                headless=False,  # HEADED — WAF needs a visible browser to renew tokens
                viewport={"width": 1280, "height": 800},
                user_agent=DEFAULT_UA,
            )
            page = ctx.new_page()
            page.goto(INSTAMART_URL, wait_until="domcontentloaded", timeout=60000)
            log(f"  Waiting {wait_seconds}s for WAF challenge to resolve...")
            time.sleep(wait_seconds)

            # Reload to confirm session is alive
            page.reload(wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)

            # Save cookies
            cookies = ctx.cookies()
            cookie_parts = []
            for c in cookies:
                if "swiggy.com" in (c.get("domain") or ""):
                    cookie_parts.append(f"{c['name']}={c['value']}")
            cookie_header = "; ".join(cookie_parts)

            with open(os.path.join(script_dir, "cookies.json"), "w", encoding="utf-8") as f:
                json.dump(cookies, f, indent=2)
            with open(os.path.join(script_dir, "cookies.txt"), "w", encoding="utf-8") as f:
                f.write(cookie_header)

            config_path = os.path.join(script_dir, "config.json")
            if os.path.isfile(config_path):
                config = tracker.load_config(config_path)
                config.setdefault("auth", {})["cookie"] = cookie_header
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump(config, f, indent=2)

            ctx.close()
            log("  Cookies refreshed successfully.")
            return True
    except Exception as e:
        log(f"  Cookie refresh failed: {e}")
        return False


# ─── Checker loop ────────────────────────────────────────────────────────────

def run_checker(pw, args, pincodes, products, store_overrides, script_dir, results_summary,
                tg_token, tg_chat):
    """Run stock check loop. Returns (checked, waf_pincode_idx, waf_hit)."""
    use_persistent = args.persistent and os.path.isdir(os.path.join(script_dir, ".pw-profile"))

    if use_persistent:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=os.path.join(script_dir, ".pw-profile"),
            headless=args.headless,
            viewport={"width": 1280, "height": 800},
            user_agent=DEFAULT_UA,
        )
    else:
        cookies = load_cookies_for_playwright(args.config)
        if not cookies:
            log("No cookies. Run refresh_cookies.py first, or use --persistent.")
            return 0, -1, False
        browser = pw.chromium.launch(headless=args.headless)
        context = browser.new_context(viewport={"width": 1280, "height": 800}, user_agent=DEFAULT_UA)
        context.add_cookies(cookies)

    page = context.new_page()
    try:
        page.goto(INSTAMART_URL, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:
        log(f"Initial page load failed: {e}")

    total = len(pincodes)
    checked = 0
    waf_hit = False
    waf_idx = -1
    consecutive_unknown = 0

    for i, pincode in enumerate(pincodes):
        if waf_hit:
            break
        log(f"== Pincode {pincode} ({i+1}/{total}) ==")

        store_ids = store_overrides.get(pincode)
        if not store_ids:
            log(f"  No store_overrides for {pincode}, skipping")
            continue

        if not set_location(context.request, pincode):
            log(f"  Failed to set location, skipping")
            continue

        for product in products:
            product_id = product.get("id")
            label = product.get("label") or product_id
            if not product_id:
                continue

            data, api_name = fetch_product(context.request, product_id, store_ids, debug=args.debug)

            if api_name == "WAF":
                log(f"  {label} ({product_id}) -> WAF_BLOCKED")
                waf_hit = True
                waf_idx = i
                break

            if data is None:
                log(f"  {label} ({product_id}) -> NO_DATA")
                results_summary[product_id]["error"].append(pincode)
                continue

            if args.save_responses:
                out_path = os.path.join(script_dir, f"response_{pincode}_{product_id}.json")
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)

            avail = tracker.extract_availability(data, product_id)

            if avail is True:
                status = "IN_STOCK"
                results_summary[product_id]["in_stock"].append(pincode)
                consecutive_unknown = 0
                # Send Telegram alert immediately
                alert = format_stock_alert(label, product_id, pincode, status)
                if alert and tg_token:
                    send_telegram(tg_token, tg_chat, alert)
            elif avail is False:
                status = "OUT_OF_STOCK"
                results_summary[product_id]["out_of_stock"].append(pincode)
                consecutive_unknown = 0
            else:
                status = "UNKNOWN"
                results_summary[product_id]["error"].append(pincode)
                consecutive_unknown += 1
                if consecutive_unknown >= 5:
                    waf_hit = True
                    waf_idx = i
                    break

            log(f"  {label} ({product_id}) -> {status}")
            checked += 1

    if use_persistent:
        context.close()
    else:
        context.close()
        browser.close()

    return checked, waf_idx, waf_hit


# ─── Main ────────────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description="Instamart Stock Tracker with Telegram Alerts")
    parser.add_argument("--config", default="config.json", help="Config path")
    parser.add_argument("--headless", action="store_true", help="Run browser headless")
    parser.add_argument("--persistent", action="store_true", help="Use .pw-profile")
    parser.add_argument("--limit-pincodes", type=int, default=0)
    parser.add_argument("--pincode", type=str, default="")
    parser.add_argument("--limit-products", type=int, default=0)
    parser.add_argument("--product-id", type=str, default="")
    parser.add_argument("--save-responses", action="store_true")
    parser.add_argument("--no-auto-refresh", action="store_true", help="Disable auto cookie refresh")
    parser.add_argument("--no-telegram", action="store_true", help="Disable Telegram alerts")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    config = tracker.load_config(args.config)
    pincodes = config.get("pincodes") or []
    products = config.get("products") or []
    store_overrides = config.get("store_overrides") or {}

    # Telegram config
    tg_config = config.get("telegram") or {}
    tg_token = "" if args.no_telegram else tg_config.get("bot_token", "")
    tg_chat = "" if args.no_telegram else tg_config.get("chat_id", "")

    if not pincodes or not products:
        log("No pincodes or products in config.")
        return 1

    if args.product_id:
        products = [p for p in products if (p.get("id") or "").upper() == (args.product_id or "").upper()]
        if not products:
            log(f"No product with id '{args.product_id}' in config.")
            return 1

    if args.pincode:
        pin = str(args.pincode).strip()
        if pin in pincodes:
            pincodes = [pin]
        else:
            log(f"Pincode {pin} not in config.")
            return 1

    if args.limit_pincodes:
        pincodes = pincodes[:args.limit_pincodes]
    if args.limit_products:
        products = products[:args.limit_products]

    script_dir = os.path.dirname(os.path.abspath(__file__))

    results_summary = {}
    for p in products:
        results_summary[p["id"]] = {"in_stock": [], "out_of_stock": [], "error": []}

    # Send start notification
    if tg_token:
        start_msg = (
            f"<b>Instamart Tracker Started</b>\n\n"
            f"Products: <b>{len(products)}</b>\n"
            f"Pincodes: <b>{len(pincodes)}</b>\n"
            f"Total checks: <b>{len(products) * len(pincodes)}</b>"
        )
        send_telegram(tg_token, tg_chat, start_msg)

    start_time = time.time()
    total_checked = 0
    remaining_pincodes = list(pincodes)
    refreshes_done = 0

    while remaining_pincodes:
        with sync_playwright() as pw:
            checked, waf_idx, waf_hit = run_checker(
                pw, args, remaining_pincodes, products, store_overrides,
                script_dir, results_summary, tg_token, tg_chat
            )
        total_checked += checked

        if not waf_hit or waf_idx < 0:
            break

        # WAF hit — try auto-refresh with HEADED browser
        if args.no_auto_refresh:
            log("\n*** Session expired. Run: python refresh_cookies.py ***")
            if tg_token:
                send_telegram(tg_token, tg_chat, "Session expired. Auto-refresh disabled. Run refresh_cookies.py manually.")
            break

        if refreshes_done >= MAX_AUTO_REFRESHES:
            log(f"\n*** Max auto-refresh attempts ({MAX_AUTO_REFRESHES}) reached. ***")
            if tg_token:
                send_telegram(tg_token, tg_chat,
                              f"Session expired after {refreshes_done} auto-refresh attempts.\n"
                              f"Checked {total_checked} combinations before stopping.")
            break

        refreshes_done += 1
        wait_secs = 25 + (refreshes_done * 10)  # 35s, 45s, 55s
        log(f"\n*** Auto-refreshing cookies (attempt {refreshes_done}/{MAX_AUTO_REFRESHES}, headed browser, {wait_secs}s wait) ***")

        if tg_token:
            send_telegram(tg_token, tg_chat,
                          f"WAF detected at pincode {remaining_pincodes[waf_idx]}. "
                          f"Auto-refreshing cookies (attempt {refreshes_done})...")

        success = auto_refresh_cookies(script_dir, wait_seconds=wait_secs)
        if not success:
            log("*** Auto-refresh failed. ***")
            if tg_token:
                send_telegram(tg_token, tg_chat, "Auto cookie refresh failed. Run refresh_cookies.py manually.")
            break

        remaining_pincodes = remaining_pincodes[waf_idx:]
        log(f"Resuming from pincode {remaining_pincodes[0]} ({len(remaining_pincodes)} remaining)...\n")

    elapsed = time.time() - start_time

    # Print summary to console
    log("")
    log("=" * 60)
    log("SUMMARY")
    log("=" * 60)
    for product in products:
        pid = product["id"]
        label = product.get("label") or pid
        s = results_summary[pid]
        in_count = len(s["in_stock"])
        out_count = len(s["out_of_stock"])
        err_count = len(s["error"])
        log(f"  {label} ({pid}): IN_STOCK={in_count}  OUT_OF_STOCK={out_count}  ERROR={err_count}")
        if s["in_stock"]:
            log(f"    In stock at: {', '.join(s['in_stock'])}")
    log(f"\nChecked {total_checked} combinations across {len(pincodes)} pincodes in {int(elapsed)}s.")
    if refreshes_done:
        log(f"Auto-refreshed cookies {refreshes_done} time(s).")

    # Send summary to Telegram
    if tg_token:
        summary_msg = format_summary_message(products, results_summary, len(pincodes),
                                             total_checked, refreshes_done, elapsed)
        send_telegram(tg_token, tg_chat, summary_msg)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
