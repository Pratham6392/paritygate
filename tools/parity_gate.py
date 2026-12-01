"""CI gate: fail unless live shadow parity meets the threshold.

Usage
  python -m tools.parity_gate --min-parity 100 --min-compared 200 --window 120

Exit codes: 0 pass, 1 parity below threshold, 2 not enough data / proxy unreachable.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

DEFAULT_PROXY_URL = "http://127.0.0.1:8000"
DEFAULT_MIN_PARITY = 100.0
DEFAULT_MIN_COMPARED = 100
DEFAULT_WINDOW_S = 120
TIMEOUT_S = 5


def fetch_metrics(proxy_url: str, window_s: int) -> dict:
    with urllib.request.urlopen(f"{proxy_url}/api/metrics?window={window_s}", timeout=TIMEOUT_S) as response:
        return json.load(response)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--proxy", default=DEFAULT_PROXY_URL)
    parser.add_argument("--min-parity", type=float, default=DEFAULT_MIN_PARITY)
    parser.add_argument("--min-compared", type=int, default=DEFAULT_MIN_COMPARED)
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW_S)
    args = parser.parse_args(argv)
    try:
        metrics = fetch_metrics(args.proxy.rstrip("/"), args.window)
    except (urllib.error.URLError, OSError, ValueError) as error:
        print(f"error: cannot read metrics from {args.proxy}: {error}", file=sys.stderr)
        return 2

    window = metrics["window"]
    if window["compared"] < args.min_compared:
        print(f"error: only {window['compared']} comparisons in {args.window}s (need {args.min_compared})", file=sys.stderr)
        return 2
    print(f"parity {window['parity_pct']}% over {window['compared']} comparisons "
          f"({window['shadow_error']} shadow errors, {window['dropped']} dropped)")
    if window["parity_pct"] >= args.min_parity and window["shadow_error"] == 0:
        print("PASS")
        return 0
    print(f"FAIL: need {args.min_parity}% parity and zero shadow errors. Top fingerprints:")
    for fp in metrics["top_fingerprints"][:5]:
        if fp["count_window"]:
            print(f"  {fp['fingerprint_id']} x{fp['count_window']}  {fp['stage']} › {fp['section']} ({fp['kind']})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
