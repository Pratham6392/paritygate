"""CI ratchet #2: a behaviour change in v1_python must ship with a matching v2_rust change.

While both implementations are live, editing only v1 silently re-opens the
parity gap. Docs-only edits (*.md) are exempt.

Override: set PARITYGATE_ALLOW_V1_ONLY=1, which the guardrails workflow does only
for PRs labelled `v1-only-change` (e.g. a refactor with no behaviour change).

Usage: python ci/check_dual_change.py --base origin/main
"""

from __future__ import annotations

import argparse
import os
import sys

from gitdiff import GitError, changes_since

V1_PREFIX = "v1_python/"
V2_PREFIX = "v2_rust/src/"
EXEMPT_SUFFIXES = (".md",)
OVERRIDE_ENV = "PARITYGATE_ALLOW_V1_ONLY"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="ref to compare against, e.g. origin/main")
    args = parser.parse_args()
    try:
        paths = [change.path for change in changes_since(args.base)]
    except GitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    v1 = [p for p in paths if p.startswith(V1_PREFIX) and not p.endswith(EXEMPT_SUFFIXES)]
    v2 = [p for p in paths if p.startswith(V2_PREFIX)]
    if not v1 or v2:
        print(f"ok: {len(v1)} v1 file(s) changed, {len(v2)} v2 file(s) changed")
        return 0
    if os.environ.get(OVERRIDE_ENV) == "1":
        print(f"warning: v1-only change allowed by {OVERRIDE_ENV}=1")
        return 0
    print("FAIL: v1_python changed but v2_rust/src did not:")
    for path in v1:
        print(f"  {path}")
    print("Port the change to v2_rust (and add a golden case for it), or ask a human to apply the")
    print("`v1-only-change` label if this has no observable behaviour change.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
