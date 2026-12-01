"""Outer loop: turn the top bug fingerprint into a brief for a coding agent.

Usage
  python -m tools.next_fingerprint                  # print the brief
  claude -p "$(python -m tools.next_fingerprint)"   # hand it straight to Claude Code

Reads only structural data from data/parity.db — the brief can never leak user text.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from proxy.config import DEFAULT_DB_PATH
from proxy.store import ParityStore

# Short on purpose: after `make restart-v2`, a fixed fingerprint should leave the brief within a minute.
DEFAULT_WINDOW_S = 60
TOP_LIFT_TAGS = 5
MIN_LIFT = 1.2
PERCENT = 100

STAGE_FILES = {
    "validate": ("v1_python/stages/validate.py", "v2_rust/src/stages/validate.rs"),
    "settings": ("v1_python/stages/settings.py", "v2_rust/src/stages/settings.rs"),
    "prompt_build": ("v1_python/stages/prompt_build.py", "v2_rust/src/stages/prompt_build.rs"),
    "output_parse": ("v1_python/stages/output_parse.py", "v2_rust/src/stages/output_parse.rs"),
    "response": ("v1_python/pipeline.py", "v2_rust/src/pipeline.rs"),
}


def _tag_lifts(store: ParityStore, fingerprint: dict, since: float) -> list[str]:
    """Tags over-represented among this fingerprint's hits compared with all compared traffic."""
    baseline = {row["tag"]: row["compared"] for row in store.tag_breakdown(since)}
    total_compared = store.outcome_counts(since)["compared"] or 1
    lines = []
    for row in store.fingerprint_tags(fingerprint["fingerprint_id"], since):
        share_in_fp = row["count"] / fingerprint["count_window"]
        share_overall = baseline.get(row["tag"], 0) / total_compared
        lift = share_in_fp / share_overall if share_overall else float("inf")
        if lift >= MIN_LIFT or share_in_fp == 1:
            lines.append((lift, f"  - {row['tag']}: {share_in_fp:.0%} of hits vs {share_overall:.0%} of traffic ({lift:.1f}x)"))
    return [line for _, line in sorted(lines, reverse=True)[:TOP_LIFT_TAGS]]


def build_brief(store: ParityStore, window_s: int, rank: int) -> str | None:
    since = time.time() - window_s
    fingerprints = [fp for fp in store.top_fingerprints(since) if fp["count_window"] > 0]
    if len(fingerprints) < rank:
        return None
    fp = fingerprints[rank - 1]
    mismatches = sum(f["count_window"] for f in fingerprints) or 1
    v1_file, v2_file = STAGE_FILES.get(fp["stage"], ("v1_python/", "v2_rust/src/"))
    tags = _tag_lifts(store, fp, since) or ["  - (no tag is over-represented)"]
    return "\n".join([
        f"# ParityGate: fix fingerprint {fp['fingerprint_id']}",
        "",
        f"{fp['count_window']} hits in the last {window_s}s ({PERCENT * fp['count_window'] / mismatches:.0f}% of mismatches).",
        f"- stage:   {fp['stage']}",
        f"- section: {fp['section']}",
        f"- kind:    {fp['kind']}",
        f"- smallest first_diff_index: {fp['min_first_diff_index']}, average length_delta: {fp['avg_length_delta']}",
        f"- last seen: {time.time() - fp['last_seen']:.0f}s ago",
        "",
        "Feature tags over-represented in these mismatches:",
        *tags,
        "",
        "## Task",
        f"v2_rust diverges from v1_python (the source of truth) at {fp['stage']} › {fp['section']}.",
        "Follow CLAUDE.md. In short:",
        f"1. Compare {v1_file} with {v2_file} and find the behaviour that explains the tags above.",
        "2. Reproduce it: add a NEW case under tests/golden/cases/ (never edit an existing one) and run",
        "   `python -m tools.record_golden <new-file>` to record v1's output.",
        "3. Fix v2_rust only. Never change v1_python to match v2, and never hardcode values v1 fetches at runtime.",
        "4. Verify with `make check` (inner loop) and `make test`, then `make restart-v2` and confirm",
        f"   {fp['fingerprint_id']} drops to 0 on the dashboard.",
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW_S, help="look-back in seconds")
    parser.add_argument("--rank", type=int, default=1, help="1 = most frequent fingerprint")
    args = parser.parse_args(argv)
    if args.window <= 0 or args.rank <= 0:
        parser.error("--window and --rank must be positive")
    if not Path(args.db).exists():
        print(f"error: {args.db} does not exist — start the stack and send traffic first", file=sys.stderr)
        return 1
    store = ParityStore(args.db)
    try:
        brief = build_brief(store, args.window, args.rank)
    finally:
        store.close()
    print(brief or f"No mismatches in the last {args.window}s. v2 is at parity. 🎉")
    return 0


if __name__ == "__main__":
    sys.exit(main())
