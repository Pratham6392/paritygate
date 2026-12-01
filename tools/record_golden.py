"""Record the expected output of new golden cases by running them through v1 in-process.

Usage
  python -m tools.record_golden tests/golden/cases/my_case.json [...]

Only fills in a missing "expected" block. Recorded cases are immutable: to change
behaviour, add a new case.
"""

from __future__ import annotations

import asyncio
import json
import sys

from tools.golden import GOLDEN_REQUEST_ID, GoldenCase, GoldenCaseError, case_paths, load_case
from v1_python.pipeline import PipelineDeps, run_pipeline
from v1_python.upstream import FixedCompletionSource, StaticToolConfigSource


async def run_v1(case: GoldenCase) -> dict:
    deps = PipelineDeps(StaticToolConfigSource(case.tool_config), FixedCompletionSource(case.llm_reply))
    outcome = await run_pipeline(case.raw_request, GOLDEN_REQUEST_ID, deps)
    return {"status": outcome.status, "body": outcome.body, "checkpoints": outcome.checkpoints}


def record(case: GoldenCase) -> str:
    if case.expected is not None:
        return f"skip   {case.path.name} (already recorded; golden cases are immutable)"
    document = {**case.document, "expected": asyncio.run(run_v1(case))}
    case.path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return f"record {case.path.name} -> HTTP {document['expected']['status']}"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        for path in case_paths(argv):
            print(record(load_case(path)))
    except GoldenCaseError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
