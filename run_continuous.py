"""
Run Instamart stock tracker continuously: check all products on all pincodes every 5 minutes.
Sends Telegram alerts when in stock and auto-refreshes cookies on WAF/expiry.

Usage:
  python run_continuous.py
  python run_continuous.py --interval 300
"""
import argparse
import os
import subprocess
import sys
import time
from datetime import datetime


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Instamart tracker every N minutes")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between full runs (default: 300 = 5 min)")
    parser.add_argument("--config", default="config.json", help="Config path (passed to tracker)")
    parser.add_argument("--headless", action="store_true", default=True, help="Run browser headless (default: True)")
    parser.add_argument("--no-headless", action="store_true", help="Run browser with UI")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    tracker_script = os.path.join(script_dir, "tracker_browser.py")
    interval = max(60, args.interval)
    headless = args.headless and not args.no_headless

    if not os.path.isfile(tracker_script):
        log(f"Not found: {tracker_script}")
        return 1
    if not os.path.isfile(os.path.join(script_dir, args.config)):
        log(f"Config not found: {args.config}")
        return 1

    log("Instamart continuous tracker started.")
    log(f"Interval: {interval} seconds | Headless: {headless}")
    log("Press Ctrl+C to stop.\n")

    run_count = 0
    while True:
        run_count += 1
        log(f"--- Run #{run_count} ---")
        cmd = [
            sys.executable,
            tracker_script,
            "--persistent",
            "--config", args.config,
        ]
        if headless:
            cmd.append("--headless")

        try:
            rc = subprocess.run(cmd, cwd=script_dir)
            if rc.returncode != 0:
                log(f"Tracker exited with code {rc.returncode}")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log(f"Error running tracker: {e}")

        log(f"Next run in {interval} seconds...\n")
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            log("Stopped by user.")
            break

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nExiting.")
        raise SystemExit(0)
