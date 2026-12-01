"""CI ratchet #1: golden cases are append-only.

Adding a case tightens the contract and is always allowed. Modifying, renaming
or deleting a recorded case would let an agent make a failing port "pass" by
editing the test, so it fails the build.

Override (a human decision, never an agent's): set PARITYGATE_ALLOW_GOLDEN_EDITS=1,
which the guardrails workflow does only for PRs labelled `golden-update-approved`.

Usage: python ci/check_locked_golden.py --base origin/main
"""

from __future__ import annotations

import argparse
import os
import sys

from gitdiff import STATUS_ADDED, STATUS_UNTRACKED, GitError, changes_since

LOCKED_PREFIX = "tests/golden/"
OVERRIDE_ENV = "PARITYGATE_ALLOW_GOLDEN_EDITS"
ALLOWED_STATUSES = {STATUS_ADDED, STATUS_UNTRACKED}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="ref to compare against, e.g. origin/main")
    args = parser.parse_args()
    try:
        changes = changes_since(args.base)
    except GitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    violations = [c for c in changes if c.path.startswith(LOCKED_PREFIX) and c.status not in ALLOWED_STATUSES]
    if not violations:
        print("ok: golden cases were only added, never edited or removed")
        return 0
    if os.environ.get(OVERRIDE_ENV) == "1":
        print(f"warning: {len(violations)} golden edit(s) allowed by {OVERRIDE_ENV}=1")
        return 0
    print("FAIL: existing golden cases are locked (append-only):")
    for change in violations:
        print(f"  {change.status}  {change.path}")
    print("Add a NEW case instead. If the reference behaviour really changed, ask a human to apply the")
    print("`golden-update-approved` label.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
