import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Dict, Optional

import requests

BASE_URL = "https://www.swiggy.com"
INSTAMART_URL = f"{BASE_URL}/instamart"

# Match Instamart app/browser API requests (from your curl)
DEFAULT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
)
# Headers matching Instamart item API curl (accept, referer, x-build-version, etc.)
INSTAMART_API_HEADERS = {
    "accept": "*/*",
    "accept-language": "en-MM,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
    "content-type": "application/json",
    "referer": INSTAMART_URL,
    "origin": BASE_URL,
    "dnt": "1",
    "priority": "u=1, i",
    "x-build-version": "2.320.0",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_cookie(config: Dict[str, Any], override: str, config_path: str) -> str:
    """Resolve cookie: CLI override > config.auth.cookie > cookies.txt next to config."""
    if override and override.strip():
        return override.strip()
    cookie = (config.get("auth") or {}).get("cookie") or ""
    if isinstance(cookie, str) and cookie.strip():
        return cookie.strip()
    config_dir = os.path.dirname(os.path.abspath(config_path))
    cookie_file = os.path.join(config_dir, "cookies.txt")
    if os.path.isfile(cookie_file):
        try:
            with open(cookie_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return ""


def run_automated_refresh(config_path: str, wait_seconds: int = 60) -> bool:
    """Run refresh_cookies.py with headed browser; wait_seconds lets you solve any WAF challenge in the browser."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(script_dir, "refresh_cookies.py")
    if not os.path.isfile(script):
        log(f"Refresh script not found: {script}")
        return False
    cmd = [
        sys.executable,
        script,
        "--config", os.path.abspath(config_path),
        "--wait-seconds", str(wait_seconds),
    ]
    log("Launching headed browser for cookie refresh (complete any challenge if shown)...")
    try:
        result = subprocess.run(
            cmd,
            cwd=script_dir,
            timeout=120,
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        log("Refresh timed out.")
        return False
    except Exception as e:
        log(f"Refresh failed: {e}")
        return False


def parse_cookie_string(cookie: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in cookie.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        out[name.strip()] = value.strip()
    return out


def apply_cookies(session: requests.Session, cookie: str) -> None:
    if not cookie:
        return
    cookies = parse_cookie_string(cookie)
    for name, value in cookies.items():
        session.cookies.set(name, value, domain="www.swiggy.com", path="/")


def make_session(cookie: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"user-agent": DEFAULT_UA})
    session.headers.update(INSTAMART_API_HEADERS)
    apply_cookies(session, cookie)
    return session


def request_json(session: requests.Session, method: str, url: str, **kwargs: Any) -> Dict[str, Any]:
    resp = session.request(method, url, timeout=30, **kwargs)
    try:
        return resp.json()
    except Exception:
        raise RuntimeError(f"Non-JSON response from {url} (status {resp.status_code})")


def detect_waf(resp: requests.Response) -> Optional[str]:
    action = resp.headers.get("x-amzn-waf-action")
    if action:
        return action
    if resp.status_code in (202, 403):
        return "challenge"
    return None


def extract_store_ids_from_response(data: Any) -> Optional[Dict[str, str]]:
    """Extract storeId, primaryStoreId, secondaryStoreId from select-location or home/v2 response."""
    return _extract_store_ids_from_obj(data)


def _extract_store_ids_from_obj(obj: Any) -> Optional[Dict[str, str]]:
    """Recursively find storeId, primaryStoreId, secondaryStoreId or podId/podDetailsList in API response."""
    if isinstance(obj, dict):
        # Select-location / home response: IM_PAGE_CONFIGS has podDetails.podId and podDetailsList[]
        pod_details = obj.get("podDetails") or {}
        pod_list = obj.get("podDetailsList") or []
        if isinstance(pod_details, dict) and pod_details.get("podId"):
            primary = str(pod_details["podId"]).strip()
            secondary = ""
            if len(pod_list) > 1 and isinstance(pod_list[1], dict) and pod_list[1].get("podId"):
                secondary = str(pod_list[1]["podId"]).strip()
            return {
                "storeId": primary,
                "primaryStoreId": primary,
                "secondaryStoreId": secondary or "",
            }
        sid = obj.get("storeId") or obj.get("primaryStoreId")
        if sid and str(sid).strip():
            primary = str(sid).strip()
            secondary = ""
            if obj.get("secondaryStoreId"):
                secondary = str(obj["secondaryStoreId"]).strip()
            elif isinstance(obj.get("secondaryStore"), list) and obj["secondaryStore"]:
                secondary = str(obj["secondaryStore"][0].get("id", "")).strip()
            return {
                "storeId": primary,
                "primaryStoreId": primary,
                "secondaryStoreId": secondary or "",
            }
        for v in obj.values():
            out = _extract_store_ids_from_obj(v)
            if out:
                return out
    elif isinstance(obj, list):
        for v in obj:
            out = _extract_store_ids_from_obj(v)
            if out:
                return out
    return None


def _select_location_payload(pincode: str, session: requests.Session) -> Dict[str, Any]:
    """Get lat/lng/address for pincode and build select-location payload."""
    session.get(INSTAMART_URL, headers={"accept": "text/html"})
    sugg = request_json(
        session,
        "GET",
        f"{BASE_URL}/api/instamart/maps/suggestions",
        params={"input": pincode},
        headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
    )
    if not sugg.get("data"):
        raise RuntimeError(f"No location suggestions for pincode {pincode}")
    place_id = sugg["data"][0]["place_id"]
    addr = request_json(
        session,
        "GET",
        f"{BASE_URL}/api/instamart/maps/address-widgets",
        params={
            "intent": "ANY",
            "service_line": "INSTAMART",
            "address_type": "OTHERS",
            "address_action": "NEW",
            "place_id": place_id,
        },
        headers={"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL},
    )
    address = addr["data"]["address"]
    lat = float(address["location"]["lat"])
    lng = float(address["location"]["lng"])
    formatted = address.get("metadata", {}).get("formattedAddress", "")
    return {
        "lat": lat,
        "lng": lng,
        "address": formatted,
        "addressId": "",
        "annotation": formatted or "other",
        "clientId": "INSTAMART-APP",
    }


SELECT_LOCATION_RETRIES = 3
SELECT_LOCATION_RETRY_DELAY = 1.0
DEFAULT_LAYOUT_ID = "4987"


def resolve_location(session: requests.Session, pincode: str) -> Dict[str, Any]:
    """Set location via select-location/v2; returns location info and store IDs if present in response."""
    payload = _select_location_payload(pincode, session)
    url = f"{BASE_URL}/api/instamart/home/select-location/v2"
    headers = {"accept": "application/json, text/plain, */*", "referer": INSTAMART_URL}
    last_error: Optional[Exception] = None
    for attempt in range(SELECT_LOCATION_RETRIES):
        try:
            resp = session.post(url, json={"data": payload}, headers=headers, timeout=30)
            if detect_waf(resp):
                raise RuntimeError("WAF challenge detected")
            if resp.status_code != 200:
                raise RuntimeError(f"select-location failed with status {resp.status_code}")
            data = resp.json()
            if "data" not in data:
                raise RuntimeError(f"select-location error: {data}")
            out = {
                "lat": payload["lat"],
                "lng": payload["lng"],
                "address": payload["address"],
            }
            store_ids = _extract_store_ids_from_obj(data)
            if store_ids:
                out["storeIds"] = store_ids
            return out
        except Exception as e:
            last_error = e
            if attempt < SELECT_LOCATION_RETRIES - 1:
                time.sleep(SELECT_LOCATION_RETRY_DELAY)
    raise RuntimeError(last_error)


def extract_store_details(html: str) -> Optional[Dict[str, Any]]:
    idx = 0
    while True:
        idx = html.find('"storeDetailsV2"', idx)
        if idx == -1:
            return None

        # Skip null placeholders.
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


def fetch_home_v2(
    session: requests.Session,
    offset: int = 1,
    layout_id: str = DEFAULT_LAYOUT_ID,
    store_ids: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """GET instamart/home/v2; optional store_ids for query params. Response may contain store details."""
    params = {
        "offset": offset,
        "layoutId": layout_id,
        "clientId": "INSTAMART-APP",
    }
    if store_ids:
        params["storeId"] = store_ids.get("storeId", "")
        params["primaryStoreId"] = store_ids.get("primaryStoreId", "")
        if store_ids.get("secondaryStoreId"):
            params["secondaryStoreId"] = store_ids["secondaryStoreId"]
    resp = session.get(
        f"{BASE_URL}/api/instamart/home/v2",
        params=params,
        timeout=30,
    )
    if detect_waf(resp):
        raise RuntimeError("WAF challenge detected")
    return resp.json()


STORE_RESOLVE_RETRIES = 3
STORE_RESOLVE_RETRY_DELAY = 1.0


def resolve_store_ids(session: requests.Session, location_data: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Resolve store IDs: from select-location response, then HTML storeDetailsV2, then home/v2. Retries on failure (no WAF)."""
    if location_data and location_data.get("storeIds"):
        return location_data["storeIds"]

    last_error: Optional[Exception] = None
    for attempt in range(STORE_RESOLVE_RETRIES):
        try:
            html = session.get(INSTAMART_URL, headers={"accept": "text/html"}, timeout=30).text
            store = extract_store_details(html)
            if store:
                primary = store.get("primaryStore", {}).get("id") or ""
                secondary_list = store.get("secondaryStore") or []
                secondary = secondary_list[0].get("id") if secondary_list else ""
                return {
                    "storeId": primary,
                    "primaryStoreId": primary,
                    "secondaryStoreId": secondary,
                }
        except Exception as e:
            last_error = e
        try:
            data = fetch_home_v2(session, offset=1, layout_id=DEFAULT_LAYOUT_ID, store_ids=None)
            ids = _extract_store_ids_from_obj(data)
            if ids:
                return ids
        except Exception as e:
            last_error = e
        if attempt < STORE_RESOLVE_RETRIES - 1:
            time.sleep(STORE_RESOLVE_RETRY_DELAY)
    raise RuntimeError(last_error or RuntimeError("Unable to resolve store IDs from HTML or home/v2"))


def load_item_request_headers(config_path: str = "config.json") -> Dict[str, str]:
    """Load optional headers (e.g. matcher) from request_headers.json next to config."""
    config_dir = os.path.dirname(os.path.abspath(config_path))
    path = os.path.join(config_dir, "request_headers.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            out = json.load(f)
        return out if isinstance(out, dict) else {}
    except Exception:
        return {}


def fetch_item(session: requests.Session, product_id: str, store_ids: Dict[str, str], config_path: str = "config.json") -> requests.Response:
    """GET item/v2/{product_id}/widgets - same URL and params as your curl."""
    params = {
        "storeId": store_ids.get("storeId", ""),
        "primaryStoreId": store_ids.get("primaryStoreId", ""),
    }
    if store_ids.get("secondaryStoreId"):
        params["secondaryStoreId"] = store_ids["secondaryStoreId"]

    headers = {"referer": f"{INSTAMART_URL}/item/{product_id}"}
    headers.update(load_item_request_headers(config_path))

    url = f"{BASE_URL}/api/instamart/item/v2/{product_id}/widgets"
    return session.get(
        url,
        params=params,
        headers=headers,
        timeout=30,
    )


def extract_store_closed(obj: Any) -> Optional[bool]:
    """Detect if the response indicates store is closed (vs product out of stock)."""
    if isinstance(obj, dict):
        for key in ("storeClosed", "isStoreClosed", "store_closed", "closed"):
            if key in obj and isinstance(obj[key], bool):
                return obj[key]
        if "storeStatus" in obj and isinstance(obj["storeStatus"], str):
            val = obj["storeStatus"].upper()
            if "CLOSED" in val or "NOT_OPEN" in val:
                return True
            if "OPEN" in val:
                return False
        for v in obj.values():
            res = extract_store_closed(v)
            if res is not None:
                return res
    elif isinstance(obj, list):
        for v in obj:
            res = extract_store_closed(v)
            if res is not None:
                return res
    return None


def _obj_product_id(obj: Any) -> Optional[str]:
    """Get product id from dict (id or productId), normalised for comparison."""
    if not isinstance(obj, dict):
        return None
    for key in ("id", "productId", "product_id"):
        v = obj.get(key)
        if isinstance(v, str) and len(v) == 10 and v.isalnum():
            return v.upper()
    return None


def _complimentary_item_availability(data: Any, product_id: str) -> Optional[bool]:
    """Complimentary-item API: empty cards => out of stock; non-empty with parentPid match => in stock."""
    if not product_id or not isinstance(data, dict):
        return None
    inner = data.get("data") if "data" in data else data
    if not isinstance(inner, dict):
        return None
    cards = inner.get("cards")
    if not isinstance(cards, list):
        return None
    if len(cards) == 0:
        return False  # empty cards = product out of stock
    pid = (product_id or "").upper()
    for card_wrap in cards:
        if not isinstance(card_wrap, dict):
            continue
        card = card_wrap.get("card") or card_wrap
        if not isinstance(card, dict):
            continue
        inner_card = card.get("card") or card
        if not isinstance(inner_card, dict):
            continue
        analytics = inner_card.get("analytics") or {}
        ctx = analytics.get("context") if isinstance(analytics, dict) else None
        if isinstance(ctx, str) and "parentPid" in ctx and pid in ctx:
            return True  # this widget is for our product's page => in stock
    return None  # cards present but no parentPid match (different format?)


def extract_availability(obj: Any, product_id: Optional[str] = None) -> Optional[bool]:
    """Extract stock availability from item API. If product_id is set, only use availability
    from an object that refers to that product (avoids using inStock from 'Frequently bought together' items)."""
    if isinstance(obj, dict):
        # Complimentary-item API: empty cards = out of stock; cards with parentPid = our product = in stock
        if product_id:
            comp = _complimentary_item_availability(obj, product_id)
            if comp is not None:
                return comp
        obj_pid = _obj_product_id(obj)
        has_availability = False
        avail_value: Optional[bool] = None
        for key in ("skuAvailable", "inStock", "isAvailable", "available", "isServiceable"):
            if key in obj and isinstance(obj[key], bool):
                has_availability = True
                avail_value = obj[key]
                break
        if not has_availability:
            if "availabilityStatus" in obj and isinstance(obj["availabilityStatus"], str):
                has_availability = True
                val = obj["availabilityStatus"].upper()
                if "OUT" in val or "UNAVAILABLE" in val or "SOLD" in val:
                    avail_value = False
                elif "IN" in val or "AVAILABLE" in val or "SERVICEABLE" in val:
                    avail_value = True
        if not has_availability:
            if "stock" in obj and isinstance(obj["stock"], (int, float)):
                has_availability = True
                avail_value = obj["stock"] > 0
            elif "inventory" in obj and isinstance(obj["inventory"], (int, float)):
                has_availability = True
                avail_value = obj["inventory"] > 0
        if has_availability and avail_value is not None:
            if product_id is None:
                return avail_value
            # Only use this value if this object is for the requested product
            if obj_pid and obj_pid == (product_id or "").upper():
                return avail_value
            # If this dict has availability but is for another product, ignore and keep searching

        for v in obj.values():
            res = extract_availability(v, product_id)
            if res is not None:
                return res
    elif isinstance(obj, list):
        for v in obj:
            res = extract_availability(v, product_id)
            if res is not None:
                return res
    return None


def extract_name(obj: Any) -> Optional[str]:
    if isinstance(obj, dict):
        for key in ("name", "title", "displayName"):
            if key in obj and isinstance(obj[key], str) and obj[key].strip():
                return obj[key].strip()
        for v in obj.values():
            res = extract_name(v)
            if res:
                return res
    elif isinstance(obj, list):
        for v in obj:
            res = extract_name(v)
            if res:
                return res
    return None


def run_once(config: Dict[str, Any], cookie_override: str, dump_dir: Optional[str], config_path: str = "config.json", skip_auto_refresh: bool = False) -> int:
    cookie = get_cookie(config, cookie_override, config_path)
    if not cookie and not skip_auto_refresh:
        log("No cookie found; starting automated refresh (headed browser)...")
        if run_automated_refresh(config_path):
            config = load_config(config_path)
            cookie = get_cookie(config, cookie_override, config_path)
        if not cookie:
            log("No cookie after refresh. Set config.auth.cookie or run refresh_cookies.py --wait")
            return 2
    elif not cookie:
        log("No cookie found. Set config.auth.cookie, run refresh_cookies.py, or put a Cookie header in cookies.txt")
        return 2
    session = make_session(cookie)

    pincodes = config.get("pincodes") or []
    if not pincodes:
        raise RuntimeError("No pincodes configured")

    products = config.get("products") or []
    if not products:
        raise RuntimeError("No products configured")

    store_overrides = config.get("store_overrides") or {}

    for pincode in pincodes:
        log(f"== Pincode {pincode} ==")
        if pincode in store_overrides:
            store_ids = store_overrides[pincode]
            log(f"Using store override: {store_ids}")
        else:
            location_data = resolve_location(session, pincode)
            try:
                store_ids = resolve_store_ids(session, location_data)
            except RuntimeError as e:
                if "Unable to extract storeDetailsV2" in str(e) or "Unable to resolve store IDs" in str(e):
                    log("Store details not ready (store may have just opened), retrying once...")
                    time.sleep(2)
                    store_ids = resolve_store_ids(session, location_data)
                else:
                    raise
            log(f"Resolved store IDs: {store_ids}")

        for product in products:
            product_id = product.get("id")
            label = product.get("label") or ""
            if not product_id:
                continue
            resp = fetch_item(session, product_id, store_ids, config_path)
            waf = detect_waf(resp)
            if waf:
                log("WAF challenge detected. Triggering automated cookie refresh (headed browser)...")
                return 2  # Caller may retry after refresh

            if resp.status_code != 200:
                log(f"{product_id} {label} -> HTTP {resp.status_code}")
                continue

            try:
                data = resp.json()
            except Exception:
                log(f"{product_id} {label} -> Non-JSON response")
                continue

            if dump_dir:
                os.makedirs(dump_dir, exist_ok=True)
                with open(os.path.join(dump_dir, f"{pincode}_{product_id}.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)

            available = extract_availability(data, product_id)
            store_closed = extract_store_closed(data)
            name = extract_name(data) or label or product_id
            if store_closed is True:
                status = "STORE_CLOSED"
            elif available is True:
                status = "IN_STOCK"
            elif available is False:
                status = "OUT_OF_STOCK"
            else:
                status = "UNKNOWN"

            log(f"{name} ({product_id}) -> {status}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Swiggy Instamart availability tracker")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument("--cookie", default="", help="Override cookie header value")
    parser.add_argument("--dump", default="", help="Dump raw responses to this directory")
    args = parser.parse_args()

    config = load_config(args.config)
    poll_seconds = int(config.get("poll_seconds") or 300)

    def do_run() -> int:
        return run_once(config, args.cookie, args.dump or None, args.config)

    if args.once:
        rc = do_run()
        for retry in range(2):  # up to 2 refresh attempts
            if rc != 2:
                break
            log("Attempting automated cookie refresh (headed browser)...")
            if run_automated_refresh(args.config):
                config = load_config(args.config)
                rc = run_once(config, args.cookie, args.dump or None, args.config, skip_auto_refresh=True)
            else:
                break
        return rc

    while True:
        try:
            rc = do_run()
            if rc == 2:
                log("Attempting automated cookie refresh (headed browser)...")
                if run_automated_refresh(args.config):
                    config = load_config(args.config)
                    rc = do_run()
            if rc != 0:
                return rc
        except Exception as e:
            log(f"Error: {e}")
        log(f"Sleeping {poll_seconds} seconds...")
        time.sleep(poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
