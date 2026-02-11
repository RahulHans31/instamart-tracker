import argparse
import json
import os
import time
from typing import Any, Dict, Optional

from playwright.sync_api import sync_playwright

BASE_URL = "https://www.swiggy.com"
INSTAMART_URL = f"{BASE_URL}/instamart"

# Match tracker (Instamart API)
DEFAULT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
)
REQUEST_HEADERS_FILE = "request_headers.json"
# Headers we capture from the browser's item API request and replay in tracker
CAPTURE_HEADERS = ("matcher",)


def log(msg: str) -> None:
    print(msg, flush=True)


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(path: str, data: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def extract_store_details(html: str) -> Optional[Dict[str, Any]]:
    idx = 0
    while True:
        idx = html.find('"storeDetailsV2"', idx)
        if idx == -1:
            return None

        tail = html[idx: idx + 40]
        if '"storeDetailsV2":null' in tail:
            idx += len('"storeDetailsV2"')
            continue

        start = html.find("{", idx)
        if start == -1:
            idx += len('"storeDetailsV2"')
            continue

        depth = 0
        end = None
        for i in range(start, len(html)):
            ch = html[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end is None:
            idx += len('"storeDetailsV2"')
            continue

        try:
            obj = json.loads(html[start:end])
        except Exception:
            idx += len('"storeDetailsV2"')
            continue

        if isinstance(obj, dict) and obj.get("storeId"):
            return obj

        idx += len('"storeDetailsV2"')


def cookies_to_header(cookies: list[dict]) -> str:
    parts = []
    for c in cookies:
        domain = c.get("domain", "") or ""
        if "swiggy.com" not in domain:
            continue
        name = c.get("name")
        value = c.get("value")
        if not name:
            continue
        parts.append(f"{name}={value}")
    return "; ".join(parts)


def set_location(request, pincode: str) -> None:
    sugg = request.get(
        f"{BASE_URL}/api/instamart/maps/suggestions",
        params={"input": pincode},
        headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
        timeout=30000,
    )
    sugg_data = sugg.json()
    if not sugg_data.get("data"):
        raise RuntimeError(f"No location suggestions for pincode {pincode}")

    place_id = sugg_data["data"][0]["place_id"]
    addr = request.get(
        f"{BASE_URL}/api/instamart/maps/address-widgets",
        params={
            "intent": "ANY",
            "service_line": "INSTAMART",
            "address_type": "OTHERS",
            "address_action": "NEW",
            "place_id": place_id,
        },
        headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
        timeout=30000,
    )
    addr_data = addr.json()["data"]["address"]
    lat = float(addr_data["location"]["lat"])
    lng = float(addr_data["location"]["lng"])
    formatted = addr_data.get("metadata", {}).get("formattedAddress", "")

    payload = {
        "lat": lat,
        "lng": lng,
        "address": formatted,
        "addressId": "",
        "annotation": "other",
        "clientId": "INSTAMART-APP",
    }
    resp = request.post(
        f"{BASE_URL}/api/instamart/home/select-location/v2",
        data={"data": payload},
        headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
        timeout=30000,
    )
    if resp.status != 200:
        raise RuntimeError(f"select-location failed with status {resp.status}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh Swiggy Instamart cookies using Playwright")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--pincode", default="", help="Override pincode")
    parser.add_argument("--product", default="", help="Optional product ID to validate API access")
    parser.add_argument("--headless", action="store_true", help="Run browser headless")
    parser.add_argument("--wait", action="store_true", help="Wait for manual challenge completion")
    parser.add_argument("--wait-seconds", type=int, default=60, help="If no stdin, sleep this many seconds")
    args = parser.parse_args()

    config = load_config(args.config)
    pincodes = config.get("pincodes") or []
    products = config.get("products") or []

    pincode = args.pincode or (pincodes[0] if pincodes else "")
    product_id = args.product or (products[0]["id"] if products else "")

    if not pincode:
        raise RuntimeError("No pincode found. Provide --pincode or set pincodes in config.json")

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=".pw-profile",
            headless=args.headless,
            viewport={"width": 1280, "height": 800},
            user_agent=DEFAULT_UA,
        )
        page = context.new_page()
        page.goto(INSTAMART_URL, wait_until="domcontentloaded", timeout=60000)

        if args.wait:
            log("If you see a challenge page, solve it in the browser.")
            try:
                log("Press Enter here when done...")
                input()
            except EOFError:
                log(f"No stdin available; waiting {args.wait_seconds} seconds before continuing...")
                time.sleep(args.wait_seconds)
        elif args.wait_seconds and args.wait_seconds > 0:
            log(f"Waiting {args.wait_seconds}s for any challenge; complete it in the browser if needed.")
            time.sleep(args.wait_seconds)

        # Set location using API calls inside the browser context
        set_location(context.request, pincode)

        # Refresh HTML and extract store IDs
        page.reload(wait_until="domcontentloaded")
        html = page.content()
        store = extract_store_details(html)
        if not store:
            # Fallback: fetch HTML directly via request API
            resp = context.request.get(INSTAMART_URL, headers={"accept": "text/html"}, timeout=30000)
            html = resp.text()
            store = extract_store_details(html)
        if store:
            primary = store.get("primaryStore", {}).get("id") or ""
            secondary_list = store.get("secondaryStore") or []
            secondary = secondary_list[0].get("id") if secondary_list else ""
            log(f"Resolved store IDs: storeId={primary} secondaryStoreId={secondary}")
        else:
            primary = ""
            secondary = ""
            log("Warning: storeDetailsV2 not found in HTML")

        # Navigate to item page so browser makes the item API request; capture its headers (e.g. matcher)
        captured_headers: Dict[str, str] = {}

        def on_request(req):
            url = req.url
            if "/api/instamart/item/v2/" in url and "/widgets" in url:
                for h in CAPTURE_HEADERS:
                    v = req.headers.get(h)
                    if v:
                        captured_headers[h] = v

        if product_id and primary:
            page.on("request", on_request)
            item_url = f"{INSTAMART_URL}/item/{product_id}"
            log(f"Loading item page to capture API request headers: {item_url}")
            try:
                page.goto(item_url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(2)
            except Exception as e:
                log(f"Item page load: {e}")
            if captured_headers:
                with open(REQUEST_HEADERS_FILE, "w", encoding="utf-8") as f:
                    json.dump(captured_headers, f, indent=2)
                log(f"Saved request headers to {REQUEST_HEADERS_FILE}: {list(captured_headers.keys())}")
            else:
                params = {"storeId": primary, "primaryStoreId": primary}
                if secondary:
                    params["secondaryStoreId"] = secondary
                resp = context.request.get(
                    f"{BASE_URL}/api/instamart/item/v2/{product_id}/widgets",
                    params=params,
                    headers={"accept": "application/json, text/plain, */*", "referer": f"{INSTAMART_URL}/item/{product_id}"},
                    timeout=30000,
                )
                log(f"Item API check status: {resp.status}")

        cookies = context.cookies()
        cookie_header = cookies_to_header(cookies)

        # Save cookie artifacts
        with open("cookies.json", "w", encoding="utf-8") as f:
            json.dump(cookies, f, indent=2)
        with open("cookies.txt", "w", encoding="utf-8") as f:
            f.write(cookie_header)

        # Update config.json
        config.setdefault("auth", {})["cookie"] = cookie_header
        save_config(args.config, config)

        log("Updated config.json auth.cookie and wrote cookies.txt / cookies.json")

        context.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
