import argparse
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

import tracker

POSTAL_API = "https://api.postalpincode.in/pincode"

DELHI_STATES = {"DELHI", "NCT OF DELHI"}
GURUGRAM_DISTRICTS = {"GURGAON", "GURUGRAM"}

DEFAULT_RANGES = ["110001-110999", "122000-122999"]


def log(msg: str) -> None:
    print(msg, flush=True)


def parse_range(spec: str) -> Tuple[int, int]:
    if "-" not in spec:
        val = int(spec)
        return val, val
    start, end = spec.split("-", 1)
    return int(start), int(end)


def expand_ranges(ranges: List[str]) -> List[str]:
    pins: List[str] = []
    for spec in ranges:
        start, end = parse_range(spec)
        if end < start:
            start, end = end, start
        for pin in range(start, end + 1):
            pins.append(f"{pin:06d}")
    return pins


def postal_lookup(pincode: str) -> Optional[Dict[str, Any]]:
    try:
        resp = requests.get(
            f"{POSTAL_API}/{pincode}",
            headers={"user-agent": tracker.DEFAULT_UA},
            timeout=30,
        )
        data = resp.json()
    except Exception:
        return None

    if not data or not isinstance(data, list):
        return None

    entry = data[0]
    if entry.get("Status") != "Success":
        return None

    return entry


def is_target_pincode(entry: Dict[str, Any]) -> bool:
    offices = entry.get("PostOffice") or []
    for office in offices:
        state = (office.get("State") or "").upper()
        district = (office.get("District") or "").upper()
        if state in DELHI_STATES:
            return True
        if state == "HARYANA" and district in GURUGRAM_DISTRICTS:
            return True
    return False


def get_store_details(session: requests.Session) -> Optional[Dict[str, Any]]:
    html = session.get(tracker.INSTAMART_URL, headers={"accept": "text/html"}, timeout=30).text
    return tracker.extract_store_details(html)


def to_store_ids(store: Dict[str, Any]) -> Dict[str, str]:
    primary = store.get("primaryStore", {}).get("id") or ""
    secondary_list = store.get("secondaryStore") or []
    secondary = secondary_list[0].get("id") if secondary_list else ""
    return {
        "storeId": primary,
        "primaryStoreId": primary,
        "secondaryStoreId": secondary,
    }


def try_select_location(session: requests.Session, pincode: str) -> Tuple[bool, str, Optional[Dict[str, str]]]:
    """Returns (ok, reason, store_ids_from_response). Store IDs may be in select-location response."""
    select_retries = 3
    select_delay = 1.0
    try:
        session.get(tracker.INSTAMART_URL, headers={"accept": "text/html"}, timeout=30)
        sugg = tracker.request_json(
            session,
            "GET",
            f"{tracker.BASE_URL}/api/instamart/maps/suggestions",
            params={"input": pincode},
            headers={"accept": "application/json, text/plain, */*", "referer": tracker.INSTAMART_URL},
        )
        if not sugg.get("data"):
            return False, "NO_SUGGESTIONS", None

        place_id = sugg["data"][0]["place_id"]
        addr = tracker.request_json(
            session,
            "GET",
            f"{tracker.BASE_URL}/api/instamart/maps/address-widgets",
            params={
                "intent": "ANY",
                "service_line": "INSTAMART",
                "address_type": "OTHERS",
                "address_action": "NEW",
                "place_id": place_id,
            },
            headers={"accept": "application/json, text/plain, */*", "referer": tracker.INSTAMART_URL},
        )

        address = addr["data"]["address"]
        lat = float(address["location"]["lat"])
        lng = float(address["location"]["lng"])
        formatted = address.get("metadata", {}).get("formattedAddress", "")
        payload = {
            "lat": lat,
            "lng": lng,
            "address": formatted,
            "addressId": "",
            "annotation": formatted or "other",
            "clientId": "INSTAMART-APP",
        }

        last_error: Optional[str] = None
        for attempt in range(select_retries):
            resp = session.post(
                f"{tracker.BASE_URL}/api/instamart/home/select-location/v2",
                json={"data": payload},
                headers={"accept": "application/json, text/plain, */*", "referer": tracker.INSTAMART_URL},
                timeout=30,
            )
            waf = tracker.detect_waf(resp)
            if waf:
                return False, "WAF", None
            try:
                data = resp.json()
            except Exception:
                last_error = "Non-JSON response"
                if attempt < select_retries - 1:
                    time.sleep(select_delay)
                continue
            if "data" not in data:
                if data.get("statusCode") == "ERR_NON_2XX_3XX_RESPONSE":
                    return False, "NOT_SERVICEABLE", None
                last_error = data.get("statusCode") or "UNKNOWN"
                if attempt < select_retries - 1:
                    time.sleep(select_delay)
                continue
            store_ids = tracker.extract_store_ids_from_response(data)
            return True, "OK", store_ids
        return False, last_error or "UNKNOWN", None
    except Exception as e:
        return False, f"ERROR_{e}", None


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover Instamart store IDs for Delhi/Gurugram pincodes")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--output", default="stores_by_pincode.json", help="Output JSON mapping")
    parser.add_argument("--range", action="append", dest="ranges", help="Pincode range (e.g., 110001-110999)")
    parser.add_argument("--pincode", action="append", dest="pincodes", help="Single pincode to discover (e.g. 132001); allowed even outside Delhi/Gurugram")
    parser.add_argument("--delay", type=float, default=0.1, help="Delay between pincode checks in seconds")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of pincodes processed")
    parser.add_argument("--resume", action="store_true", help="Resume from existing output file")
    parser.add_argument("--replace", action="store_true", help="Replace config.pincodes and store_overrides")
    parser.add_argument("--save-when-closed", action="store_true", help="Save store IDs even when store is not serviceable (e.g. closed); use when stores will open later")
    parser.add_argument("--flush", type=int, default=50, help="Write progress every N processed pincodes")
    parser.add_argument("--retries", type=int, default=2, help="Retries for select-location failures")
    parser.add_argument("--retry-delay", type=float, default=0.5, help="Delay between retries in seconds")
    args = parser.parse_args()

    config = tracker.load_config(args.config)
    cookie = tracker.get_cookie(config, "", args.config)
    if not cookie:
        raise RuntimeError(
            "No cookie found. Run: python refresh_cookies.py --wait\n"
            "Or set config.auth.cookie / put Cookie header in cookies.txt"
        )

    ranges = args.ranges or DEFAULT_RANGES
    candidates = expand_ranges(ranges)
    extra_pins = [p.strip() for p in (args.pincodes or []) if p and p.strip()]
    for p in extra_pins:
        if p not in candidates:
            candidates.append(p)
    allow_any_pincode = set(extra_pins)

    existing: Dict[str, Any] = {}
    if args.resume:
        try:
            with open(args.output, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = {}

    session = tracker.make_session(cookie)

    results: Dict[str, Any] = dict(existing)

    def save_progress() -> None:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)

        store_overrides = config.get("store_overrides") or {}
        if args.replace:
            store_overrides = {}

        for pin, store_ids in results.items():
            store_overrides[pin] = store_ids

        if args.replace:
            config["pincodes"] = sorted(list(results.keys()))
        else:
            existing_pins = set(config.get("pincodes") or [])
            for pin in results.keys():
                existing_pins.add(pin)
            config["pincodes"] = sorted(existing_pins)

        config["store_overrides"] = store_overrides
        with open(args.config, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)

    processed = 0
    for pin in candidates:
        if args.limit and processed >= args.limit:
            break
        if pin in results:
            continue

        entry = postal_lookup(pin)
        if not entry:
            processed += 1
            continue
        if pin not in allow_any_pincode and not is_target_pincode(entry):
            processed += 1
            continue

        store = None
        store_ids_from_api: Optional[Dict[str, str]] = None
        skip_unavailable_log = False
        last_error: Optional[str] = None
        for attempt in range(args.retries + 1):
            ok, reason, store_ids_from_api = try_select_location(session, pin)
            if ok:
                last_error = None
                break

            if reason == "WAF":
                log(f"{pin} -> WAF challenge detected; refresh cookies and retry.")
                return 2

            if reason == "NOT_SERVICEABLE":
                log(f"{pin} -> NOT_SERVICEABLE")
                store = None
                skip_unavailable_log = True
                last_error = None
                break

            last_error = reason
            if attempt < args.retries:
                time.sleep(args.retry_delay)

        if last_error is not None:
            log(f"{pin} -> ERROR {last_error}")
            processed += 1
            time.sleep(args.delay)
            continue

        if store_ids_from_api:
            store_ids = store_ids_from_api
            log(f"{pin} -> {store_ids} (from select-location response)")
            results[pin] = store_ids
            processed += 1
            time.sleep(args.delay)
            if args.flush and processed % args.flush == 0:
                save_progress()
            continue

        store = get_store_details(session)
        if not store:
            if skip_unavailable_log:
                processed += 1
                time.sleep(args.delay)
                continue
            log(f"{pin} -> NOT_AVAILABLE (no storeDetailsV2)")
            processed += 1
            time.sleep(args.delay)
            continue

        serviceability = (store.get("serviceabilityStatus") or "").upper()
        store_ids = to_store_ids(store)
        if serviceability != "SERVICEABLE":
            if args.save_when_closed and store_ids.get("storeId"):
                results[pin] = store_ids
                log(f"{pin} -> saved for when store opens ({serviceability or 'unknown'}): {store_ids}")
            else:
                log(f"{pin} -> NOT_SERVICEABLE ({serviceability or 'unknown'})")
            processed += 1
            time.sleep(args.delay)
            continue

        results[pin] = store_ids
        log(f"{pin} -> {store_ids}")

        processed += 1
        time.sleep(args.delay)
        if args.flush and processed % args.flush == 0:
            save_progress()

    save_progress()

    log(f"Done. Serviceable pincodes: {len(results)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
